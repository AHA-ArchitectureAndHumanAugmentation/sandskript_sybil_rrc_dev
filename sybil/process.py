"""
Sybil — step 2: tween a converted path into the robot's reach.

WHAT THIS FILE IS FOR
This is 302, run in-process instead of as a subprocess. Takes what
convert.py produced and pulls it onto the shell the robot can actually
reach.

    COMPAS frames (from convert.py)
        -> blended toward TARGET_RADIUS
        -> clamped to SAFETY_RADIUS
        -> frames rebuilt radiating outward from SPHERE_CENTER

THE MATH IS UNCHANGED
This is 302's ToolpathMorph and RadialShell, verbatim — same T, same
TARGET_RADIUS, same clamp, same radial normals. If the tween needs
changing, it changes here.

RadialShell itself lives in sybil/toolpath.py, not duplicated here — lanes
and watering use the exact same shell this file tweens onto, so a lane can
never end up somewhere this step would not have allowed.

SAVING
process() writes to data/processed the same way 302 always did, so 304 can
still pick up "the newest processed path" for a manual re-run, and a day's
work leaves the same trail on disk it always has.

302_process_toolpath.py still exists as a standalone script for processing
a file by hand. Nothing here calls it.

Lives in the RRC repo only:
    sandskript_sybil_rrc_dev/sybil/process.py
"""

from __future__ import annotations

from compas.data import json_dump
from compas.geometry import Frame, Plane

from fixed_geometry import SPHERE_CENTER, SAFETY_RADIUS
from sybil import config
from sybil.toolpath import RadialShell


# ==========================================================================
# SETTINGS
#
# 302's own settings, moved here unchanged.
# ==========================================================================

TARGET_RADIUS = 400.0
# The radius the tween pulls toward, in mm. At T = 1.0 every point would
# land exactly here. This is 302's own value, unchanged.

T = 0.25
# The blend factor. 0.0 = the path exactly as converted. 1.0 = fully on the
# TARGET_RADIUS shell. 0.25 keeps most of the drawn shape while pulling it
# toward the reachable zone. This is 302's own value, unchanged.

# ==========================================================================


def tween(frames, t=None, target_radius=None):
    """The tween itself: blend every point toward TARGET_RADIUS, clamp to
    SAFETY_RADIUS, rebuild the frame radiating outward from SPHERE_CENTER."""
    t = T if t is None else t
    target_radius = TARGET_RADIUS if target_radius is None else target_radius

    safety_shell = RadialShell(SPHERE_CENTER, SAFETY_RADIUS)

    tweened = []
    for frame in frames:
        point = frame.point

        direction = point - SPHERE_CENTER
        direction.unitize()
        target_point = SPHERE_CENTER + direction * target_radius
        blended = point + (target_point - point) * t

        blended = safety_shell.clamp(blended)

        normal = blended - SPHERE_CENTER
        normal.unitize()
        tweened.append(Frame.from_plane(Plane(blended, normal)))

    return tweened


def process(frames, name, tile_id=None, t=None, target_radius=None):
    """Tween, then save to data/processed exactly as 302 always did.

    name is the base filename — same one convert.py's save used, so the two
    files sit side by side as <name>_compas.json and <name>_processed.json,
    matching the naming 301/302 always produced.

    Returns (tweened_frames, output_path).
    """
    tweened = tween(frames, t=t, target_radius=target_radius)

    out_dir = config.PROCESSED_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "{}_processed.json".format(name)
    json_dump({"frames": tweened, "tile_id": tile_id}, out_path)

    return tweened, out_path


# --------------------------------------------------------------------------
# Check: python -m sybil.process
# --------------------------------------------------------------------------

if __name__ == "__main__":
    from compas.geometry import Frame as _Frame

    frames = [_Frame([500 + i * 10, 900, 700 + i * 5], [1, 0, 0], [0, 1, 0])
              for i in range(20)]

    tweened = tween(frames)
    print("{} frames tweened".format(len(tweened)))

    for f in tweened:
        d = f.point.distance_to_point(SPHERE_CENTER)
        assert d <= SAFETY_RADIUS + 1.0, "tween left the reach radius"
    print("  all within SAFETY_RADIUS ({:.0f} mm)".format(SAFETY_RADIUS))

    d0 = frames[0].point.distance_to_point(SPHERE_CENTER)
    d1 = tweened[0].point.distance_to_point(SPHERE_CENTER)
    print("  point 0: {:.0f} mm from centre before, {:.0f} mm after (T={})".format(
        d0, d1, T))

    saved, path = process(frames, "test-001", tile_id="tile_001")
    print("\nsaved to {}".format(path))
    assert path.exists()
    path.unlink()

    print("\nprocess ok")
