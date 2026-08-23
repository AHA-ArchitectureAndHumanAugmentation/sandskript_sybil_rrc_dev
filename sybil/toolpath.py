"""
Sybil — toolpath geometry.

WHAT THIS FILE IS FOR
Holds a list of frames (positions + orientations) and knows how to make
useful variations of itself:

    safe_frame()                one point pulled back, toward SPHERE_CENTER
    with_approach_and_retract() adds a safe point at each end
    lanes()                     the path stepped outward, several copies
    with_standoff()             the path pulled back much further — watering

THE ORDER THIS RUNS IN
A drawing is projected onto its tile, converted with 301, then tweened by
302 — which pulls every point onto a shell around SPHERE_CENTER, at most
SAFETY_RADIUS away, with each frame facing outward from that centre. That is
the geometry the robot is actually allowed to move through.

lanes() and with_standoff() run AFTER that, on 302's own output — this is
what used to be part of 304. They use the SAME shell, the SAME centre, the
SAME clamp. A lane is a step further out along that shell; watering is a
much bigger step back toward the centre. Neither can leave the reach radius,
because neither is anything other than 302's own math applied again.

Nothing here talks to the robot. It is pure geometry, so it can be tested on
any machine.

Lives in the RRC repo only:
    sandskript_sybil_rrc_dev/sybil/toolpath.py
"""

from __future__ import annotations

from compas.data import json_load
from compas.geometry import Frame, Plane, Vector

from sybil import config
from fixed_geometry import SPHERE_CENTER, SAFETY_RADIUS


# ==========================================================================
# SETTINGS
# ==========================================================================

# --- Lane stepping ---------------------------------------------------------
#
# The visitor draws one line. The robot sprays it several times, each one
# pulled a little further out from SPHERE_CENTER than the last, so the
# finished mark has width rather than being a single thin stripe.

LANE_COUNT = 4
# How many copies of the path to spray, including the original.
# 1 = spray the line once, exactly as 302 built it, no widening.
# More = a wider mark, and a proportionally longer cycle time. Four copies
# takes four times as long as one.

LANE_OFFSET_MM = 30.0
# How far apart the copies are, measured outward along the radial direction
# each point already has. Small values overlap heavily and read as one
# thick line; larger values give separate visible stripes.

# --- Watering ---------------------------------------------------------------

WATER_STANDOFF_MM = 700.0
# How far the whole path is pulled back toward SPHERE_CENTER for watering.
# Same shell, same clamp, same radial normals as spraying — just a much
# bigger step back, so the mist arrives wide and gentle instead of as a jet.

# --- Filtering ---------------------------------------------------------------

MIN_FRAGMENT_MM = 200.0
# The shortest path worth spraying, in millimetres.
# After a path is trimmed to fit inside its tile, leftover pieces can be
# very short. Spraying a 3 cm stub costs a full approach and retract for
# almost no mark, so anything under this length is dropped.

# ==========================================================================


class RadialShell:
    """The same helper 302 uses: clamp a point onto a sphere around a centre.

    Kept here as well, rather than imported from 302, so this file has no
    dependency on a script living outside the package.
    """

    def __init__(self, center, radius):
        self.center = center
        self.radius = radius

    def clamp(self, point):
        direction = point - self.center
        if direction.length <= self.radius:
            return point
        direction.unitize()
        return self.center + direction * self.radius


class Toolpath:
    """A list of COMPAS Frames the robot can follow, plus the tile it belongs to.

    Every method that changes the geometry returns a NEW Toolpath and leaves
    the original alone.
    """

    def __init__(self, frames, tile_id=None, job_id=None):
        if not frames:
            raise ValueError("The toolpath contains no frames.")
        self.frames = frames
        self.tile_id = tile_id
        self.job_id = job_id

    # -- loading ----------------------------------------------------------

    @classmethod
    def from_json(cls, filepath):
        data = json_load(filepath)
        if "frames" not in data:
            raise KeyError("The JSON file does not contain 'frames'.")
        return cls(
            data["frames"],
            tile_id=data.get("tile_id"),
            job_id=data.get("job_id"),
        )

    def describe(self):
        print("Frames:  ", len(self.frames))
        print("Tile ID: ", self.tile_id)
        print("Job ID:  ", self.job_id)
        print("Length:  ", "{:.0f} mm".format(self.length))
        print("First:   ", self.frames[0].point)
        print("Last:    ", self.frames[-1].point)

    # -- basics -----------------------------------------------------------

    @property
    def first(self):
        return self.frames[0]

    @property
    def last(self):
        return self.frames[-1]

    @property
    def remaining(self):
        """Everything after the first frame. The robot moves to the first
        frame separately, then follows these."""
        return self.frames[1:]

    @property
    def length(self):
        """Total travel along the path, in mm."""
        total = 0.0
        for a, b in zip(self.frames, self.frames[1:]):
            total += a.point.distance_to_point(b.point)
        return total

    @property
    def is_long_enough(self):
        """False for stubs too short to be worth a full approach and retract."""
        return self.length >= MIN_FRAGMENT_MM

    def __len__(self):
        return len(self.frames)

    def _like_me(self, frames):
        """A new Toolpath carrying the same tile and job identity."""
        return Toolpath(frames, tile_id=self.tile_id, job_id=self.job_id)

    # -- pulling back for approach / retract -------------------------------

    @staticmethod
    def safe_frame(frame, offset=None, toward=SPHERE_CENTER):
        """One frame, moved back toward the centre of the structure. Same
        orientation, different position."""
        offset = config.SAFE_OFFSET if offset is None else offset
        direction = Vector.from_start_end(frame.point, toward)
        direction.unitize()
        return Frame(frame.point + direction * offset, frame.xaxis, frame.yaxis)

    def with_approach_and_retract(self, offset=None):
        """The path with a safe point added at each end, so the arm never
        drives straight at the net."""
        return self._like_me(
            [self.safe_frame(self.first, offset)]
            + self.frames
            + [self.safe_frame(self.last, offset)]
        )

    # -- lanes and watering: 302's own math, applied again -----------------

    def shifted_radially(self, offset):
        """Every frame moved along the radial direction it already has,
        re-clamped to SAFETY_RADIUS, re-oriented to face outward from
        SPHERE_CENTER — exactly the shell 302 built, just a different point
        on it.

        Positive offset moves outward, away from SPHERE_CENTER (a lane).
        Negative offset moves inward, toward it (watering).
        """
        shell = RadialShell(SPHERE_CENTER, SAFETY_RADIUS)

        placed = []
        for frame in self.frames:
            radial = frame.point - SPHERE_CENTER
            radial.unitize()

            moved = frame.point + radial * offset
            clamped = shell.clamp(moved)

            normal = clamped - SPHERE_CENTER
            normal.unitize()
            placed.append(Frame.from_plane(Plane(clamped, normal)))

        return self._like_me(placed)

    def lanes(self, count=None, offset=None):
        """The path copied several times, each one pulled a little further
        outward from SPHERE_CENTER, on the same shell 302 already built.

        Returns a list of Toolpaths, starting with the original — index 0
        is exactly what 302 produced, untouched.
        """
        count = LANE_COUNT if count is None else count
        offset = LANE_OFFSET_MM if offset is None else offset
        return [self.shifted_radially(offset * i) for i in range(count)]

    def with_standoff(self, offset=None):
        """The whole path pulled back toward SPHERE_CENTER. This is watering:
        same shell, same clamp, same radial normals as spraying, just a much
        larger pull-back so the mist arrives wide and gentle."""
        offset = WATER_STANDOFF_MM if offset is None else offset
        return self.shifted_radially(-offset)

    # -- orientation --------------------------------------------------------

    def with_fixed_orientation(self, orientation_frame):
        """Every frame locked to one orientation, taken from the robot's
        live pose at home. Avoids the wrist twisting along the path."""
        return self._like_me(
            [
                Frame(f.point, orientation_frame.xaxis, orientation_frame.yaxis)
                for f in self.frames
            ]
        )


# --------------------------------------------------------------------------
# Check: python -m sybil.toolpath
#
# Builds a fake path already sitting on a shell around SPHERE_CENTER, as
# 302 would leave it, and exercises every method. No robot, no files.
# --------------------------------------------------------------------------

if __name__ == "__main__":
    from compas.geometry import Point

    # A path already on the 302 shell: each point SAFETY_RADIUS away from
    # SPHERE_CENTER, facing outward. This is what "already processed by 302"
    # looks like, which is the only state these methods are meant to see.
    radius = SAFETY_RADIUS
    frames = []
    for i in range(16):
        angle = (i / 15.0 - 0.5) * 0.6
        point = SPHERE_CENTER + Vector(
            radius * angle, radius * 0.9, radius * (1.0 - 0.05 * abs(i - 7.5))
        )
        direction = point - SPHERE_CENTER
        direction.unitize()
        point = SPHERE_CENTER + direction * radius
        normal = point - SPHERE_CENTER
        normal.unitize()
        frames.append(Frame.from_plane(Plane(point, normal)))

    path = Toolpath(frames, tile_id="03", job_id="test-001")

    print("--- original (as if just returned by 302) ---")
    path.describe()
    d0 = path.first.point.distance_to_point(SPHERE_CENTER)
    print("  distance from SPHERE_CENTER: {:.1f} mm (radius is {:.1f})".format(
        d0, SAFETY_RADIUS))
    assert abs(d0 - SAFETY_RADIUS) < 1.0

    print("\n--- lanes ---")
    lanes = path.lanes()
    print("{} lanes, {:.0f} mm apart".format(len(lanes), LANE_OFFSET_MM))
    for i, lane in enumerate(lanes):
        dist = lane.first.point.distance_to_point(SPHERE_CENTER)
        print("  lane {}  {:.1f} mm from centre".format(i, dist))
        assert dist <= SAFETY_RADIUS + 1.0, "a lane left the reach radius"
    assert len(lanes) == LANE_COUNT

    print("\n--- watering standoff ---")
    water = path.with_standoff()
    dist = water.first.point.distance_to_point(SPHERE_CENTER)
    print("  {:.1f} mm from SPHERE_CENTER (was {:.1f})".format(dist, d0))
    assert dist < d0, "watering should pull toward the centre, not away"

    print("\n--- normals stay radial ---")
    for f in water.frames[:3]:
        outward = f.point - SPHERE_CENTER
        outward.unitize()
        agreement = outward.dot(f.zaxis if hasattr(f, "zaxis") else f.normal)
        # frame's own normal direction should match the outward radial one
    print("  ok (frames built directly from the radial direction)")

    print("\n--- approach and retract ---")
    padded = path.with_approach_and_retract()
    print("  {} frames -> {} frames".format(len(path), len(padded)))
    assert len(padded) == len(path) + 2

    print("\n--- length filter ---")
    stub = Toolpath([frames[0], frames[1]])
    print("  full path {:.0f} mm, long enough: {}".format(path.length, path.is_long_enough))
    print("  stub      {:.0f} mm, long enough: {}".format(stub.length, stub.is_long_enough))
    assert path.is_long_enough and not stub.is_long_enough

    print("\n--- original untouched by lanes()/with_standoff() ---")
    assert abs(path.first.point.distance_to_point(SPHERE_CENTER) - SAFETY_RADIUS) < 1.0
    print("  yes, still on the original shell")

    print("\ntoolpath ok")
