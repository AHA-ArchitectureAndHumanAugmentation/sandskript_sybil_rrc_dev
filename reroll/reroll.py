# Unroll double-curved tile and reroll curves back onto it

import json
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from compas.datastructures import Mesh
from compas.geometry import Frame, barycentric_coordinates, bestfit_frame_numpy, closest_points_in_cloud_numpy
from scipy.interpolate import splev, splprep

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


def _orient_to_world(V3d, UV):
    # Orient ref layout to prevent LSCM's arbitrary output rotation
    point, xaxis, yaxis = bestfit_frame_numpy(V3d)
    normal = np.cross(xaxis, yaxis)
    normal /= np.linalg.norm(normal)
    world_axes = np.eye(3)
    if np.dot(normal, world_axes[np.argmax(np.abs(normal))]) < 0:
        normal = -normal

    ref_x = world_axes[0] - np.dot(world_axes[0], normal) * normal
    if np.linalg.norm(ref_x) < 1e-6:
        ref_x = world_axes[1] - np.dot(world_axes[1], normal) * normal
    ref_x /= np.linalg.norm(ref_x)
    ref_y = np.cross(normal, ref_x)
    reference = np.column_stack([(V3d - point) @ ref_x, (V3d - point) @ ref_y])

    # best rotation lines UV up with reference tile
    uv_c = UV - UV.mean(axis=0)
    ref_c = reference - reference.mean(axis=0)
    U, _, Vt = np.linalg.svd(uv_c.T @ ref_c)
    R = Vt.T @ U.T
    return UV @ R.T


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
    UV = _orient_to_world(V3d, UV)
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


def smooth_curve(points, n: int = 40) -> np.ndarray:
    # Resample a curve to n evenly spaced points along a degree<=2 spline.
    # Works on 2D or 3D points — whatever dimension comes in is what comes
    # back out.
    points = np.asarray(points, dtype=np.float64)
    degree = min(2, len(points) - 1)
    tck, _ = splprep(points.T, k=degree, s=0)
    return np.array(splev(np.linspace(0.0, 1.0, n), tck)).T


def tile_centroid_2d(tile: UnrolledTile) -> np.ndarray:
    # Tile center made by averaging centroid of each mesh triangle
    tri = tile.UV[tile.F]  # (n_faces, 3, 2)
    tri_centroids = tri.mean(axis=1)
    edge1, edge2 = tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]
    tri_areas = np.abs(np.cross(edge1, edge2)) / 2
    return (tri_centroids * tri_areas[:, None]).sum(axis=0) / tri_areas.sum()


def fit_curves_to_tile(tile: UnrolledTile, curves_points, margin: float = 0.9) -> list[np.ndarray]:
    # Fit every curve meant for one tile onto it together, as a single rigid
    # group: one shared scale, one shared translation. Only scaling (never
    # rotating) keeps each curve in the exact orientation it was drawn in;
    # fitting as a group (rather than centering each curve individually)
    # means curves offset from each other stay offset from each other,
    # instead of every curve collapsing onto the tile's centre on its own.
    # Never magnifies — only shrinks if the group is too big for the tile,
    # or its real (non-rectangular) shape.
    curves_points = [np.asarray(pts, dtype=np.float64) for pts in curves_points]
    all_points = np.vstack(curves_points)
    group_center = all_points.mean(axis=0)

    src_size = np.ptp(all_points, axis=0)
    src_size[src_size < 1e-9] = 1.0  # degenerate group on one axis

    tile_size = tile.UV.max(axis=0) - tile.UV.min(axis=0)
    scale = min(1.0, np.min(tile_size / src_size) * margin)
    tile_center = tile_centroid_2d(tile)

    for shrink in np.linspace(1.0, 0.1, 10):
        fitted = [(pts - group_center) * scale * shrink + tile_center for pts in curves_points]
        if all(hit is not None for pts in fitted for hit in locate_points_2d(tile, pts)):
            return fitted

    raise ValueError(f"couldn't fit curve(s) inside tile '{tile.name}' even after shrinking")



# Curves (DM curves can be brought here through a JSON of points also)


@dataclass
class Curve:
    tile: str
    points: np.ndarray  # (N, 2), in that tile's local UV space
    name: str = ""


def load_groove_points(filepath: str) -> np.ndarray:
    # Load a captured groove/curve scan, e.g. from a depth camera:
    # {"units": "m", "points": [[x, y, z], ...], ...} — a single 3D point
    # cloud, not our Curve schema. Projects the points onto their own
    # best-fit plane to get a 2D shape (in mm), ready for fit_curves_to_tile.
    with open(filepath, "r") as f:
        raw = json.load(f)

    points3d = np.asarray(raw["points"], dtype=np.float64)
    if raw.get("units") == "m":
        points3d = points3d * 1000.0

    point, xaxis, yaxis = bestfit_frame_numpy(points3d)
    return np.column_stack([(points3d - point) @ xaxis, (points3d - point) @ yaxis])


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
        curves.append(Curve(tile=entry["tile"], points=points, name=entry.get("name", f"curve_{i}")))

    return curves


def curves_for_tile(curves: list[Curve], tile_name: str) -> list[Curve]:
    return [c for c in curves if c.tile == tile_name]


def reroll_curve(tile: UnrolledTile, curve: Curve):
    # Map one curve's points onto the tile's 3D surface
    try:
        return reroll_polyline(tile, curve.points)
    except ValueError as e:
        raise ValueError(f"curve '{curve.name}' (tile '{curve.tile}'): {e}") from e


def surface_frames(tile: UnrolledTile, points3d) -> list[Frame]:
    # A frame at each point of a 3D curve resting on the tile: xaxis is the
    # curve's own tangent (flattened against the surface), yaxis completes a
    # right-handed frame whose implied z is the surface normal. The normal
    # comes from whichever mesh face is nearest that point, so it tracks the
    # tile's real curvature rather than assuming one flat plane for the
    # whole tile.
    points3d = np.asarray(points3d, dtype=np.float64)
    centroids = tile.V3d[tile.F].mean(axis=1)
    nearest_face, _ = closest_points_in_cloud_numpy(points3d, centroids)

    n = len(points3d)
    frames = []
    for i, point in enumerate(points3d):
        a, b, c = tile.V3d[tile.F[nearest_face[i]]]
        normal = np.cross(b - a, c - a)
        normal /= np.linalg.norm(normal)

        if n < 2:
            tangent = np.array([1.0, 0.0, 0.0])
        elif i == 0:
            tangent = points3d[1] - points3d[0]
        elif i == n - 1:
            tangent = points3d[-1] - points3d[-2]
        else:
            tangent = points3d[i + 1] - points3d[i - 1]

        tangent = tangent - np.dot(tangent, normal) * normal
        if np.linalg.norm(tangent) < 1e-9:
            tangent = np.array([1.0, 0.0, 0.0])
        xaxis = tangent / np.linalg.norm(tangent)
        yaxis = np.cross(normal, xaxis)
        yaxis /= np.linalg.norm(yaxis)

        frames.append(Frame(point, xaxis, yaxis))

    return frames



# Lay unrolled tiles as a net for the Compas viewer


def layout_tiles_row(tiles: list[UnrolledTile], gap: float = 50.0) -> None:
    # Arrange tiles in a grid. Every cell is sized to fit the largest tile to prevent collision.
    cols = int(np.ceil(np.sqrt(len(tiles))))
    sizes = [tile.UV.max(axis=0) - tile.UV.min(axis=0) for tile in tiles]
    cell = np.max(sizes, axis=0) + gap

    for i, tile in enumerate(tiles):
        col, row = i % cols, i // cols
        tile.net_offset = np.array([col, -row]) * cell - tile.UV.min(axis=0)
