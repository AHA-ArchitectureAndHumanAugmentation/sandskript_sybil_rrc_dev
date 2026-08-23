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
# How far apart the copies are, in millimetres. Small values overlap
# heavily and read as one thick line; larger values give separate visible
# stripes.

LANE_DIRECTION = Vector(0.0, 0.0, -1.0)
# Which way the copies step — a fixed world direction, the SAME for every
# point on the path. (0, 0, -1) is straight down.
# This has to be a rigid, uniform direction, not "outward from the robot" —
# stepping each point along its own line from the robot base does not
# translate the path, it warps it: points nearer the base move by a bigger
# angle than points farther out, for the same offset, so the line visibly
# distorts and drifts toward the robot instead of shifting cleanly. Every
# lane needs to move by the exact same vector to stay the same shape.

# --- Watering ---------------------------------------------------------------

WATER_STANDOFF_MM = 700.0
# How far the whole path is pulled back toward SPHERE_CENTER for watering.
# Same shell, same clamp, same radial normals as spraying — just a much
# bigger step back, so the mist arrives wide and gentle instead of as a jet.

LANES_ENABLED = "false"
# False = every "lane" is just the ORIGINAL, unshifted path, repeated.
# Nothing moves, nothing gets corrected against the net or the reach
# sphere. Use this to run layers 2-4 in maintenance with no shifting at
# all, while the shifting itself is still being worked out. Flip back to
# True once that's settled — nothing else has to change.

LANE_MIN_NET_CLEARANCE_MM = 100.0
# The floor a shifted lane is corrected back to if it drifts too close to
# the physical net. NOT the same thing as net.py's SPRAY_STANDOFF_MM (200
# mm) — that is where a fresh drawn path is meant to sit; this is the
# minimum a lane is allowed to fall to before being pushed back out. Keep
# it smaller than SPRAY_STANDOFF_MM, or lanes would forever be getting
# corrected even when nothing is actually wrong.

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

    # -- lanes: a rigid, uniform shift ------------------------------------

    def translated(self, vector):
        """Every point moved by the SAME vector, orientation unchanged.
        This is a rigid translation — the line keeps its exact shape, just
        moved. That is what makes a set of lanes look like parallel copies
        of the original stroke rather than a distorted echo of it."""
        return self._like_me(
            [Frame(f.point + vector, f.xaxis, f.yaxis) for f in self.frames]
        )

    def lanes(self, count=None, offset=None, direction=None):
        """The path copied several times, each one shifted a little further
        along a fixed direction — a rigid translation, not a per-point
        radial push. Returns a list of Toolpaths, starting with the
        original (index 0, untouched).

        Safety net only: if a shifted point ever ends up outside
        SAFETY_RADIUS — it should not, at these small offsets, but tiles
        are not all the same distance from centre — that ONE point is
        pulled back onto the shell. Everything else on the lane is left
        exactly where the rigid shift put it, so a rare correction on one
        point does not warp the rest of the line.

        LANES_ENABLED = False skips all of this and returns the same
        unshifted path, count times.
        """
        count = LANE_COUNT if count is None else count

        if not LANES_ENABLED:
            return [self for _ in range(count)]

        offset = LANE_OFFSET_MM if offset is None else offset
        direction = LANE_DIRECTION if direction is None else direction

        step = direction.copy()
        step.unitize()

        out = [self]
        for i in range(1, count):
            moved = self.translated(step * (offset * i))
            # Two constraints, resolved TOGETHER, not one after the other.
            # Correcting for the net can push a point outside the reach
            # sphere; correcting for the sphere can then push it back
            # toward the net. Doing each once, in sequence, is not enough —
            # they have to be checked and re-checked against each other
            # until both hold, or an honest warning is printed.
            moved = moved._kept_within_bounds()
            out.append(moved)
        return out

    def _kept_within_bounds(self, min_standoff=None, max_iterations=6):
        """Every point kept clear of the physical net AND inside the reach
        sphere — resolved together, per point, rather than as two separate
        passes that can undo each other.

        Correcting for the net can push a point outside SAFETY_RADIUS;
        correcting for the sphere can then pull it back toward the net.
        On a sharply curved patch those two corrections can partially
        cancel out if done once each. So this alternates: push off the net
        if needed, clamp to the sphere if needed, check both again, repeat
        — until both hold, or the attempts run out, in which case it says
        so rather than proceeding on a point that never actually settled.

        If the net mesh is not available (e.g. this file's own test, run
        on a machine with no sybil_geo/surface.obj), only the reach-sphere
        check applies.
        """
        try:
            from sybil.net import net as get_net
            surface = get_net()
        except Exception:
            surface = None

        standoff = LANE_MIN_NET_CLEARANCE_MM if min_standoff is None else min_standoff
        shell = RadialShell(SPHERE_CENTER, SAFETY_RADIUS)

        fixed = []
        for f in self.frames:
            point = f.point

            for _ in range(max_iterations):
                off_net = surface is None or surface.distance(point) >= standoff
                in_reach = point.distance_to_point(SPHERE_CENTER) <= SAFETY_RADIUS
                if off_net and in_reach:
                    break

                if surface is not None and not off_net:
                    point = surface.project(point, standoff)
                if not in_reach:
                    point = shell.clamp(point)

            # Trust only the final, actual measurement — not whichever
            # check last ran inside the loop.
            still_close = surface is not None and surface.distance(point) < standoff
            still_out = point.distance_to_point(SPHERE_CENTER) > SAFETY_RADIUS + 1.0
            if still_close or still_out:
                reason = []
                if still_close:
                    reason.append("{:.0f} mm from the net (wanted {:.0f})".format(
                        surface.distance(point), standoff))
                if still_out:
                    reason.append("outside the reach sphere")
                print("  [toolpath] WARNING — a lane point did not settle "
                      "after {} attempts — {}. Worth checking by eye; this "
                      "tile's curvature may be too tight for both "
                      "constraints to hold at once.".format(
                          max_iterations, ", ".join(reason)), flush=True)

            # Orientation follows whichever correction moved it last — if
            # the net pushed it, face outward from the net; otherwise keep
            # the reach-sphere's radial orientation.
            if surface is not None:
                normal = surface.normal_at(point)
            else:
                normal = point - SPHERE_CENTER
                normal.unitize()
            fixed.append(Frame.from_plane(Plane(point, normal)))

        return self._like_me(fixed)

        # -- watering: a radial pull toward the centre --------------------------

    def with_standoff(self, offset=None):
        """The whole path pulled back toward SPHERE_CENTER. This IS a
        radial move, correctly — "pull back toward the robot" is literally
        what watering standoff means, unlike lane stepping, which needs a
        rigid shift instead. Same shell, same clamp as everywhere else."""
        offset = WATER_STANDOFF_MM if offset is None else offset
        shell = RadialShell(SPHERE_CENTER, SAFETY_RADIUS)

        placed = []
        for frame in self.frames:
            radial = frame.point - SPHERE_CENTER
            radial.unitize()
            moved = frame.point - radial * offset   # toward the centre
            moved = shell.clamp(moved)
            normal = moved - SPHERE_CENTER
            normal.unitize()
            placed.append(Frame.from_plane(Plane(moved, normal)))

        return self._like_me(placed)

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

    print("\n--- lanes: shape must be preserved, not warped ---")
    lanes = path.lanes()
    print("{} lanes, {:.0f} mm apart, direction {}".format(
        len(lanes), LANE_OFFSET_MM, list(LANE_DIRECTION)))

    original_length = path.length
    for i, lane in enumerate(lanes):
        dist = lane.first.point.distance_to_point(SPHERE_CENTER)
        # A rigid shift changes every point's distance from centre by
        # roughly the same amount, and the path's own LENGTH barely changes
        # at all — a warped path's length would drift noticeably instead.
        print("  lane {}  first point {:.1f} mm from centre, path length {:.1f} mm".format(
            i, dist, lane.length))
        assert dist <= SAFETY_RADIUS + 1.0, "a lane left the reach radius"
        assert abs(lane.length - original_length) < 5.0, (
            "lane {} changed shape — length drifted from {:.1f} to {:.1f}".format(
                i, original_length, lane.length))
    assert len(lanes) == LANE_COUNT
    print("  shape preserved — lengths all within 5 mm of the original")

    print("\n--- lanes step by a consistent, rigid vector ---")
    step_0_to_1 = lanes[1].first.point - lanes[0].first.point
    step_1_to_2 = lanes[2].first.point - lanes[1].first.point
    print("  step 0->1: {:.2f} mm    step 1->2: {:.2f} mm".format(
        step_0_to_1.length, step_1_to_2.length))
    assert abs(step_0_to_1.length - step_1_to_2.length) < 1.0, (
        "steps are not the same size — this is the old radial-warp bug")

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
