#!/usr/bin/env python3
"""
main.py — the exhibition.

WHAT THIS IS
Start it in the morning, leave it running.

    before 10:00    waters every tile using its own pre-drawn path
    interaction     a visitor draws, the robot sprays layer 1 immediately
    maintenance     tiles drawn on this session get their remaining layers,
                    then all their watering; every other tile — A or B —
                    is watered using its own pre-drawn path
    after the last  waters every tile again

It never asks you to press Enter unless DEBUG_MODE is on. That is the
difference between this and 304 — 304 is for running one path by hand, this
runs a whole day alone.

THE FLOW FOR ONE DRAWING, DEBUG MODE
    1. this program starts, tracking's starts
    2. RRC says READY — capture is armed, a visitor may draw
    3. tracking sends PATH_READY (a real drawing, or Enter pressed by hand)
    4. RRC picks a tile (see TILE_SELECT_MODE below) and sends TILE_ASSIGNED
    5. tracking projects the drawing onto that tile, sends back JOB
    6. RRC converts and tweens it (sybil/convert.py, sybil/process.py)
    7. the viewer opens, showing exactly where the arm would go
    8. Enter runs it — for real if MODE is "execute", pretended if "preview"
    9. RRC says READY again

That is one interaction. Repeat until the window's visitor cap is reached,
then MAINTENANCE runs: each of those tiles gets one shifted lane of its
drawing per remaining layer, then watering; every tile nobody drew on this
session is watered with its own saved path instead.

SAFETY
MODE is the only gate between this and a moving robot. Check it before
running. "preview" never opens a ROS connection at all.
"""

import sys
import time as clock
from datetime import datetime, timedelta

from sybil import config, pipeline, schedule, tiles
from sybil.tiles import save_drawn_path
from sybil.executor import PreviewSession, RobotSession, ToolpathExecutor
from sybil.jobs import Job, JobKind, JobStore, new_job_id
from sybil.link import Link, LinkError, geometry_from_job
from sybil.schedule import DayMode, Phase, Plan, Schedule, WindowState
from sybil.toolpath import Toolpath


# ==========================================================================
# SETTINGS
# ==========================================================================

# --- The only safety gate ------------------------------------------------

DEBUG_MODE = True
# THE ONE SWITCH. True = sit-and-watch mode:
#
#   - the viewer opens before EVERY toolpath, so you see where the arm
#     would go before it goes there
#   - the robot waits for you to press Enter before EVERY toolpath
#   - nothing happens that you did not agree to
#
# False = unattended. No viewer, no waiting. What the exhibition uses.
#
# Overrides the gate settings in sybil/pipeline.py — this is the only place
# you need to change.

MODE = "preview"
# "preview"  Nothing connects to the robot. Every move is printed and
#            timed. Safe to run anywhere, any time.
# "execute"  Connects to ROS and moves the real arm.

# --- What to run ---------------------------------------------------------

RUN_ONLY = "interaction"
# "day"           the whole thing, start to finish.
# "interaction"   one interaction window only. Needs tracking running.
# "maintenance"   one maintenance window only, on whatever is on disk from
#                 an interaction run.
# "rotation"      the watering rotation only, once, over every tile.

# --- Time ------------------------------------------------------------------

FAST_FORWARD = 120
# How many times faster than real time the CLOCK runs.
#   1   = real time — required when testing against tracking, since its
#         waits are in real seconds.
#   120 = a whole day in a few minutes, for checking the day's shape alone.
# Ignored when MODE is "execute".

PREVIEW_MOTION_SPEED = 60
# How many times faster than real time the PREVIEW ROBOT moves. Separate
# from FAST_FORWARD: the clock can run at real speed while fake motions
# still finish instantly. Ignored when MODE is "execute".

START_AT = "10:00"
# Where in the day to begin, as "HH:MM". None in preview = play the whole
# day from the start. None in execute = start at the real time of day.

DAY_MODE = "substrate"
# "substrate"  the normal day: visitors draw, layered, then watering.
# "water"      a rest day: visitors still draw, but every pass is water.
# Overrides DAY_MODE in schedule.py.

ORIENTATION_MODE = "radial"
# "radial"  each frame keeps its own orientation from the tween — this is
#           what the viewer shows, and what every path has used so far.
# "fixed"   every frame is locked to the robot's live orientation at HOME,
#           read once right after setup(). Avoids the wrist twisting along
#           the path. Same setting, same meaning, as 304_send_to_robot.py.

SHOW_CLOCK = True
# True = every log line is stamped with the simulated time of day.

# --- Which tile a drawing lands on ----------------------------------------

TILE_SELECT_MODE = "auto"
# "auto"             pick whichever A tile has had the least substrate
#                    today. Spreads drawings across the surface on its own.
# "fixed"            always use FIXED_TILE_ID below, every single time. For
#                    testing one tile repeatedly without the selector
#                    moving around.
# "start_then_auto"  the very FIRST interaction of this run uses
#                    START_TILE_ID, then every one after that falls back to
#                    normal "auto" selection. Matches how the real
#                    exhibition should behave on session 1: start on a
#                    known tile, then let the selector take over.

FIXED_TILE_ID = "tile_001"
# Used only when TILE_SELECT_MODE is "fixed".

START_TILE_ID = "tile_012"
# Used only when TILE_SELECT_MODE is "start_then_auto" — the one tile the
# very first interaction lands on.

# ==========================================================================


class DayClock:
    """The time of day, optionally running faster than real time.

    Everything asks this rather than datetime.now(), so a whole day can be
    replayed in minutes without changing any of the logic that depends on
    it.
    """

    def __init__(self, start=None, speed=1.0):
        self.speed = max(1.0, float(speed))
        self.started_real = clock.time()
        self.started_day = start or datetime.now()

    def now(self):
        elapsed = (clock.time() - self.started_real) * self.speed
        return self.started_day + timedelta(seconds=elapsed)

    def sleep(self, seconds):
        clock.sleep(max(0.0, seconds / self.speed))

    def stamp(self):
        return self.now().strftime("%H:%M:%S")


class DayRunner:
    """One exhibition day."""

    def __init__(self):
        self.day_mode = DayMode(DAY_MODE)
        self.schedule = Schedule(day_mode=self.day_mode)
        self.tiles = tiles.registry()
        self.store = JobStore()
        self.window_state = WindowState()

        if START_AT:
            hour, minute = (int(x) for x in START_AT.split(":"))
        elif MODE == "preview":
            hour, minute = self.schedule.day_start.hour, self.schedule.day_start.minute
        else:
            hour = minute = None

        start = None
        if hour is not None:
            start = datetime.now().replace(hour=hour, minute=minute,
                                           second=0, microsecond=0)

        speed = 1.0 if MODE == "execute" else FAST_FORWARD
        self.clock = DayClock(start=start, speed=speed)

        self.session = None
        self.executor = None
        self.link = None
        self.pending_tile = None
        self.last_action_at = self.clock.now()
        self.phase = None

        # When testing one part in isolation, the window number is fixed for
        # the whole test rather than recomputed from the wall clock. Without
        # this, a debugging session that takes real minutes between button
        # presses walks straight through window boundaries mid-test — new
        # banners, the visitor count resetting to 0/4 — as if hours had
        # passed, purely because they did in real time while you were
        # reading a prompt. None of that should happen while testing.
        self.forced_window = None
        self.home_frame = None    # set once, after setup(), if ORIENTATION_MODE is "fixed"

        # For TILE_SELECT_MODE == "start_then_auto": True once the very
        # first interaction of this run has consumed START_TILE_ID.
        self.start_tile_used = False

    # -- logging ----------------------------------------------------------

    def log(self, message, indent=0):
        prefix = "{}  ".format(self.clock.stamp()) if SHOW_CLOCK else ""
        print("{}{}{}".format(prefix, "  " * indent, message), flush=True)

    def banner(self, message):
        print(flush=True)
        self.log("=" * 60)
        self.log(message)
        self.log("=" * 60)

    # -- tile choice ------------------------------------------------------

    def pick_a_tile(self):
        """Which A tile a new drawing goes on.

        "fixed" always returns the same tile. "start_then_auto" returns
        START_TILE_ID exactly once — the first interaction of this run —
        then behaves like "auto" for every one after. "auto" spreads
        drawings across whichever A tile has had the least substrate today
        — every day starts from a clean surface, so only today matters.
        """
        if TILE_SELECT_MODE == "fixed":
            tile = self.tiles.get(FIXED_TILE_ID)
            if tile is None:
                self.log("FIXED_TILE_ID {!r} does not exist".format(FIXED_TILE_ID))
            return tile

        if TILE_SELECT_MODE == "start_then_auto" and not self.start_tile_used:
            # Only one attempt at the start tile, ever — whether it worked
            # or not — or a missing START_TILE_ID would print this warning
            # and retry on every single drawing for the rest of the run.
            self.start_tile_used = True
            tile = self.tiles.get(START_TILE_ID)
            if tile is None:
                self.log("START_TILE_ID {!r} does not exist — falling back "
                         "to auto for this and every drawing after".format(
                             START_TILE_ID))
            else:
                return tile

        candidates = self.tiles.a_tiles
        if not candidates:
            return None

        used = {}
        for job in self.store.all():
            if job.kind is JobKind.A_SUBSTRATE:
                used[job.tile_id] = used.get(job.tile_id, 0) + 1

        candidates.sort(key=lambda t: used.get(t.id, 0))
        return candidates[0]

    def pick_driest_tile(self, candidates=None):
        """Whichever tile has gone longest without water. Used for idle
        work and for spreading the rotation out sensibly.

        Only considers tiles that actually HAVE a watering path. A tile
        with no path can never be watered, so it can never move off "driest"
        — without this filter, one pathless tile gets picked over and over,
        forever, since a failed attempt does nothing to its last-watered
        time.
        """
        candidates = self.tiles.tiles if candidates is None else candidates
        candidates = [t for t in candidates if t.has_path]
        if not candidates:
            return None

        last_watered = {}
        for job in self.store.all():
            if job.watered:
                last_watered[job.tile_id] = max(
                    last_watered.get(job.tile_id, ""), job.created)

        candidates = sorted(candidates, key=lambda t: last_watered.get(t.id, ""))
        return candidates[0]

    def watering_path_for(self, tile):
        """The path a tile is watered with when nothing was drawn on it
        this session — its own pre-authored path, A or B alike."""
        if not tile.has_path:
            return None
        return Toolpath.from_json(tile.path_file)

    def selected_tile_ids(self):
        """Which tiles have a drawn job on disk today — the ones that get
        the normal maintenance treatment rather than a watering-only pass."""
        return {j.tile_id for j in self.store.all()
                if j.kind in (JobKind.A_SUBSTRATE, JobKind.A_WATER)}

    # -- the link -----------------------------------------------------------

    def announce(self, state, force=False):
        """Tell tracking what the robot is doing. Drives the capture
        interlock on the other side."""
        if self.link is None:
            return
        window = self.schedule.window_number(self.clock.now())
        self.link.state(state, force=force, window=window,
                        used=self.window_state.used, cap=self.window_state.cap)

    def debug_step(self, stage, detail=""):
        """One inspection pause per meaningful stage of the pipeline —
        drawing received, tile chosen, path projected, converted, tweened —
        distinct from pipeline.gate()'s viewer+confirm, which is the LAST
        step, right before something would actually run on the robot.

        Only pauses when DEBUG_MODE is on. Enter only, nothing to skip —
        these are "I looked at it" pauses, not "should this run" gates.
        """
        if not DEBUG_MODE:
            return
        print(flush=True)
        print("  · {}{}".format(
            stage, "  —  {}".format(detail) if detail else ""), flush=True)
        input("    [Enter to continue] ")

    def say_ready(self):
        """A clear, unmissable banner marking the moment capture opens
        again — maintenance just finished, a spray just finished, or the
        day just started. This is the "it's your move, go to tracking and
        press Enter" signal."""
        used = self.window_state.used
        cap = self.window_state.cap
        print(flush=True)
        print("  ┌" + "─" * 46 + "┐", flush=True)
        print("  │  ●  READY — waiting for a drawing{}│".format(
            "  ({}/{})".format(used, cap).ljust(11)), flush=True)
        print("  └" + "─" * 46 + "┘", flush=True)
        self.announce("idle", force=True)

    def await_drawing(self):
        """One full exchange: PATH_READY in, TILE_ASSIGNED out, JOB back,
        converted, tweened. Returns a Toolpath, or None if nothing arrived
        or the round trip failed — either way the loop carries on.

        In DEBUG_MODE this pauses after every real stage — nothing here is
        skipped or reordered to make the pausing work, the same convert()
        and process() calls run exactly as they would unattended. The only
        difference is a debug_step() between them.
        """
        ready = self.link.poll_path_ready()
        if ready is None:
            return None

        job_id = ready.get("job_id")
        if not job_id:
            self.log("a drawing arrived with no job id — ignored")
            return None

        self.log("a drawing arrived — {}".format(job_id))
        self.debug_step("drawing received from tracking", job_id)

        tile = self.pick_a_tile()
        if tile is None:
            self.log("no A tile available — holding", 1)
            self.announce("holding", force=True)
            return None

        self.debug_step("tile selected", "{}  (mode: {})".format(
            tile.id, TILE_SELECT_MODE))

        material = "substrate" if self.day_mode is DayMode.SUBSTRATE else "water"
        self.link.tile_assigned(job_id, tile.id, material)
        self.announce("awaiting_job", force=True)

        job_msg = self.link.wait_for_job(job_id)
        if job_msg is None:
            self.log("the path never came back — giving up on this one", 1)
            return None

        try:
            path_data, path_file, points = geometry_from_job(job_msg)
        except LinkError as error:
            self.log("REFUSED — {}".format(error), 1)
            self.link.done(job_id, tile.id, aborted=True, reason=str(error))
            return None

        self.debug_step("path projected by tracking, received here",
                        "onto {}".format(tile.id))

        # From here on this is convert() + process() run directly — the
        # same two calls pipeline.toolpath_from_projected() makes — so a
        # debug_step can sit between them. Nothing about the geometry
        # changes; only the pausing is added.
        try:
            from sybil.convert import convert
            from sybil.process import process as process_geometry

            strokes, full_data = pipeline._strokes_from(
                path_data=path_data, path_file=path_file, points=points)

            if pipeline.SAVE_TO_DISK:
                name, _ = pipeline.save_capture(full_data, tile_id=tile.id)
            else:
                name = pipeline._timestamp()

            frames = convert(strokes)
            pipeline._save_compas(frames, name, tile.id)
            self.debug_step("converted to COMPAS frames",
                            "{} frames".format(len(frames)))

            tweened, processed_path = process_geometry(frames, name, tile_id=tile.id)
            self.debug_step("tweened into the robot's reach",
                            "{} frames -> {}".format(len(tweened), processed_path.name))

            toolpath = Toolpath(tweened, tile_id=tile.id)

        except Exception as error:
            self.log("pipeline failed — {}".format(error), 1)
            self.link.done(job_id, tile.id, aborted=True, reason=str(error))
            return None

        toolpath.job_id = job_id
        self.pending_tile = tile
        return toolpath

    # -- running one piece of work ------------------------------------------

    def run_job(self, job, layer=None):
        """Spray one layer of one job, or water it.

        LAYER 1 sprays the base path once, exactly as drawn — that is the
        live pass, in front of the visitor.

        LAYER 2, 3, 4 each spray ONE shifted lane — lane (layer - 1) — not
        every lane at once. Lane 0 is the unshifted original, so layer 2
        uses lane 1, layer 3 uses lane 2, and so on.
        """
        base = Toolpath(job.frames, tile_id=job.tile_id, job_id=job.job_id)
        if ORIENTATION_MODE == "fixed" and self.home_frame is not None:
            base = base.with_fixed_orientation(self.home_frame)

        is_water = job.kind.is_water or layer == "water"

        what = "watering" if is_water else "layer {}".format(layer)
        label = "{} on {} ({})".format(what, job.tile_id, job.source)
        is_rotation = job.source in ("tile_path", "idle")

        # The path actually about to run — NOT base. base is the unshifted
        # original; layers 2+ run a shifted lane, watering runs the
        # standoff pull-back. The viewer has to show the real thing that
        # is about to happen, not the starting point it was built from.
        #
        # context: every lane already sprayed for this job, so the viewer
        # can show "here's what's already down, here's the new one" rather
        # than one shape in isolation. lanes() is deterministic, so this is
        # just recomputed each time rather than tracked as separate state.
        context = None
        if is_water:
            to_run = base.with_standoff()
        else:
            lane_index = 0 if layer == 1 else layer - 1
            lanes = base.lanes()
            to_run = lanes[min(lane_index, len(lanes) - 1)]
            context = lanes[:lane_index] or None

        self.debug_step("toolpath ready to run", "{} frames, {:.0f} mm".format(
            len(to_run), to_run.length))

        if not pipeline.gate(to_run, label=label, is_rotation=is_rotation,
                             context=context):
            self.log("skipped by request", 1)
            return False

        self.announce("executing", force=True)

        try:
            if is_water:
                seconds = self.executor.execute(to_run, spray=True, kind="water")
                job.record_water()
                self.log("watered {} on {}".format(job.job_id, job.tile_id), 1)
            else:
                seconds = self.executor.execute(to_run, kind="spray")
                job.record_layer(layer, duration_s=seconds)
                self.log("layer {} on {} (lane {}, {:.0f} s)".format(
                    layer, job.job_id, lane_index, seconds), 1)

            self.store.save(job)
            self.last_action_at = self.clock.now()
            if self.link is not None:
                self.link.done(job.job_id, job.tile_id, layer=layer, duration_s=seconds)
            self.say_ready()
            return True

        except KeyboardInterrupt:
            raise
        except Exception as error:
            job.record_abort(str(error), layer=layer)
            self.store.save(job)
            self.log("ABORTED {} — {}".format(job.job_id, error), 1)
            if self.link is not None:
                self.link.done(job.job_id, job.tile_id, layer=layer,
                               aborted=True, reason=str(error))
            self.say_ready()
            return False

    def water_tile(self, tile, source="tile_path", window=0):
        """Water a tile with its own saved path. Used by the rotation, by
        maintenance for untouched tiles, and by idle."""
        path = self.watering_path_for(tile)
        if path is None:
            self.log("{} has no watering path — skipped".format(tile.id), 1)
            return False

        job = Job(job_id=new_job_id(window), tile_id=tile.id,
                  kind=JobKind.B_WATER, frames=path.frames,
                  window=window, source=source)
        self.store.save(job)
        return self.run_job(job, layer="water")

    # -- phases -----------------------------------------------------------

    def do_rotation(self, label):
        """Water every tile, once, using its own path. Morning and evening.

        Prints a clear per-tile line as it goes — "tile_001 watered (1/25)"
        — instead of the fact getting lost among the toolpath execution log
        that run_job() prints for every single one.
        """
        self.banner(label)
        every = self.tiles.tiles
        total = len(every)
        self.log("{} tile(s) to water".format(total))

        # Both rotations are time-boxed now — morning against the first
        # interaction window opening, evening against EVENING_WATER_END.
        # Neither runs past its own deadline; whatever tiles are left get
        # skipped and logged, same as always.
        time_boxed = self.schedule.phase(self.clock.now()) in (
            Phase.MORNING_WATER, Phase.EVENING_WATER)
        watered = 0
        skipped = 0

        for index, tile in enumerate(every, start=1):
            if time_boxed and not self.schedule.fits(
                    schedule.current_estimates()[1], now=self.clock.now()):
                remaining = total - index + 1
                self.log("out of time — {} tile(s) not watered".format(remaining), 1)
                break

            ok = self.water_tile(tile, source="tile_path")
            if ok:
                watered += 1
                print("  ✓  {} watered  ({}/{})".format(tile.id, watered, total),
                      flush=True)
            else:
                skipped += 1
                print("  ·  {} skipped — no watering path  ({}/{})".format(
                    tile.id, index, total), flush=True)

        print(flush=True)
        self.log("{} watered, {} skipped".format(watered, skipped))

    def do_interaction(self):
        """One interaction window: visitors draw, layer 1 sprays live."""
        window = (self.forced_window if self.forced_window is not None
                  else self.schedule.window_number(self.clock.now()))
        if self.window_state.sync(window):
            self.banner("INTERACTION WINDOW {} — max {} visitors".format(
                window, self.window_state.cap))
            self.say_ready()

        if self.window_state.is_full:
            self.clock.sleep(10)
            return

        drawing = self.await_drawing()
        if drawing is None:
            return

        tile = self.pending_tile
        self.pending_tile = None

        kind = (JobKind.A_SUBSTRATE if self.day_mode is DayMode.SUBSTRATE
                else JobKind.A_WATER)
        job = Job(job_id=drawing.job_id, tile_id=tile.id, kind=kind,
                  frames=drawing.frames, window=window, source="drawn")
        self.store.save(job)

        self.log("● drawing received — visitor {} of {}, tile {}".format(
            self.window_state.used + 1, self.window_state.cap, tile.id))

        ok = self.run_job(job, layer=(1 if kind is JobKind.A_SUBSTRATE else "water"))
        if ok:
            # This drawing is now what the tile waters with, until a newer
            # one replaces it. A failed or skipped spray must not overwrite
            # a perfectly good earlier path, hence the ok check.
            save_drawn_path(tile, job.frames)
        self.window_state.record(job.job_id)

    def do_maintenance(self):
        window = self.schedule.window_number(self.clock.now())

        if self.phase is not Phase.MAINTENANCE:
            self.banner("MAINTENANCE WINDOW {}  —  no drawing needed, sit back".format(window))

            selected = self.selected_tile_ids()
            due = self.store.needing_layers(window=window)
            untouched = self.tiles.unselected(selected)

            plan = self.schedule.plan_for(len(due), len(untouched),
                                          now=self.clock.now())
            self.log("{} drawing(s) to continue, {} tile(s) watering only — plan {}".format(
                len(due), len(untouched), plan.value.upper()))
            if plan is Plan.SHORT:
                self.log("layer 4 will be deferred to the last window", 1)

            self.run_maintenance(window, plan, untouched)
            return

        self.idle()

    def run_maintenance(self, window, plan, untouched_tiles):
        """Selected tiles get their remaining layers, one shifted lane each,
        then watering. Every other tile — A or B — gets watered once with
        its own saved path."""
        for layer in plan.layers:
            due = [j for j in self.store.needing_layers(window=window)
                   if j.next_layer == layer]
            if not due:
                continue

            self.log("layer {} — {} job(s)".format(layer, len(due)))
            for job in due:
                if not self.schedule.fits(schedule.current_estimates()[0],
                                          now=self.clock.now()):
                    job.record_deferred(layer)
                    self.store.save(job)
                    self.log("out of time — layer {} deferred on {}".format(
                        layer, job.job_id), 1)
                    continue
                self.run_job(job, layer=layer)

        self.log("watering — drawn tiles")
        for job in self.store.needing_water(window=window):
            self.run_job(job, layer="water")

        self.log("watering — {} untouched tile(s)".format(len(untouched_tiles)))
        for tile in untouched_tiles:
            self.water_tile(tile, source="tile_path", window=window)

        if window == len(self.schedule.windows):
            backlog = self.store.needing_layers()
            if backlog:
                self.log("clearing backlog — {} job(s) still owed a layer".format(
                    len(backlog)))
                for job in backlog:
                    while job.next_layer is not None:
                        if not self.schedule.fits(
                                schedule.current_estimates()[0],
                                now=self.clock.now()):
                            self.log("out of time — {} job(s) left unfinished".format(
                                len(self.store.needing_layers())), 1)
                            return
                        if not self.run_job(job, layer=job.next_layer):
                            break

    def idle(self):
        """Nothing to do. Water the driest tile, not too eagerly, never
        substrate."""
        quiet = (self.clock.now() - self.last_action_at).total_seconds()
        if quiet < schedule.IDLE_TIMEOUT_S:
            self.clock.sleep(15)
            return

        tile = self.pick_driest_tile()
        if tile is None:
            self.clock.sleep(30)
            return

        self.log("idle — watering {}".format(tile.id))
        self.water_tile(tile, source="idle")

    # -- running one part on its own ----------------------------------------

    def run_part(self):
        if RUN_ONLY == "rotation":
            self.do_rotation("MORNING WATERING ROTATION")
            return

        if RUN_ONLY == "interaction":
            window = self.schedule.window_number(self.clock.now()) or 1
            self.forced_window = window
            self.window_state.sync(window)
            self.banner("INTERACTION WINDOW {} — max {} visitors".format(
                window, self.window_state.cap))
            self.say_ready()
            self.log("Take your time. No clock running — this stops only when")
            self.log("the cap is reached or you press Ctrl+C.")

            # Testing one part in isolation, not the schedule as a whole — so
            # the real 30-minute window boundary does not apply here. Only
            # RUN_ONLY == "day" respects it. Nothing to race against.
            while not self.window_state.is_full:
                self.do_interaction()

            self.log("window full — {} drawing(s) done".format(self.window_state.used))
            return

        if RUN_ONLY == "maintenance":
            window = self.schedule.window_number(self.clock.now()) or 1
            selected = self.selected_tile_ids()
            due = self.store.needing_layers()
            untouched = self.tiles.unselected(selected)

            if not due and not self.store.needing_water():
                self.banner("NOTHING TO MAINTAIN")
                self.log("No drawings on disk for today.")
                self.log("Run RUN_ONLY = \"interaction\" first.")
                return

            self.banner("MAINTENANCE WINDOW {}".format(window))
            plan = self.schedule.plan_for(len(due), len(untouched), now=self.clock.now())
            self.log("{} drawing(s), {} untouched tile(s) — plan {}".format(
                len(due), len(untouched), plan.value.upper()))
            self.run_maintenance(window, plan, untouched)
            return

        raise ValueError(
            "RUN_ONLY must be day, interaction, maintenance or rotation — "
            "not {!r}".format(RUN_ONLY))

    # -- the loop ---------------------------------------------------------

    def run(self):
        self.banner("SYBIL — {} day, {} mode".format(
            self.day_mode.value.upper(), MODE.upper()))
        self.schedule.describe()
        print()
        self.tiles.describe()

        if MODE == "preview":
            session = PreviewSession(time_scale=1.0 / max(1.0, float(PREVIEW_MOTION_SPEED)))
        else:
            session = RobotSession()

        self.link = Link()
        self.link.__enter__()

        with session:
            self.session = session
            self.executor = ToolpathExecutor(session)
            self.executor.setup()

            # Read once, right after HOME, exactly when 304 does it. The
            # robot returns to this same physical pose between every job,
            # so one reading is good for the whole day.
            self.home_frame = None
            if ORIENTATION_MODE == "fixed":
                self.home_frame = session.get_frame()

            self.say_ready()

            if RUN_ONLY != "day":
                self.run_part()
                self.link.__exit__(None, None, None)
                self.link = None
                self.finish()
                return

            morning_done = False
            evening_done = False

            while True:
                now = self.clock.now()
                phase = self.schedule.phase(now)

                if phase is Phase.CLOSED:
                    # Only means "before the day has started" now — see
                    # schedule.py's phase(). Evening watering has its own
                    # branch below, symmetric to the morning one.
                    self.clock.sleep(60)

                elif phase is Phase.MORNING_WATER:
                    if not morning_done:
                        self.do_rotation("MORNING WATERING ROTATION")
                        morning_done = True
                    else:
                        self.idle()

                elif phase is Phase.INTERACTION:
                    self.do_interaction()

                elif phase is Phase.MAINTENANCE:
                    self.do_maintenance()

                elif phase is Phase.EVENING_WATER:
                    if not evening_done:
                        self.do_rotation("EVENING WATERING ROTATION")
                        evening_done = True
                        continue
                    # Evening watering is done — same "run once" shape as
                    # the morning rotation, but there is no window 5 after
                    # it, so this is where the day actually ends.
                    break

                else:
                    self.clock.sleep(60)

                if phase is not Phase.INTERACTION:
                    stray = self.link.poll_path_ready()
                    if stray is not None:
                        self.log("a drawing arrived during {} — not accepting "
                                 "right now".format(phase.value))
                        self.announce("holding", force=True)

                self.phase = phase

        self.link.__exit__(None, None, None)
        self.link = None
        self.finish()

    def finish(self):
        label = {
            "day": "DAY COMPLETE",
            "interaction": "INTERACTION WINDOW FINISHED",
            "maintenance": "MAINTENANCE WINDOW FINISHED",
            "rotation": "ROTATION FINISHED",
        }.get(RUN_ONLY, "FINISHED")
        self.banner(label)
        self.store.summary()
        print()
        schedule.timings().describe()


def apply_debug_mode():
    pipeline.SHOW_PREVIEW = DEBUG_MODE
    pipeline.CONFIRM_BEFORE_RUN = DEBUG_MODE
    pipeline.PREVIEW_ONLY_FIRST = False
    pipeline.GATE_ROTATION = DEBUG_MODE

    if RUN_ONLY != "day":
        print("\nRunning ONE PART only: {}".format(RUN_ONLY.upper()))

    if DEBUG_MODE:
        print("\n" + "=" * 60)
        print("DEBUG MODE — you are in control")
        print("=" * 60)
        print("  The viewer opens before EVERY toolpath.")
        print("  The robot waits for Enter before every toolpath.")
        print("  Press 's' instead of Enter to skip one.")
        print("  Tile selection: {}{}".format(
            TILE_SELECT_MODE, " ({})".format(FIXED_TILE_ID)
            if TILE_SELECT_MODE == "fixed" else ""))
        print("=" * 60)
    else:
        print("\nUnattended mode — no viewer, no pauses.")


def main():
    schedule.DAY_MODE = DAY_MODE
    apply_debug_mode()

    if MODE not in ("preview", "execute"):
        raise ValueError("MODE must be 'preview' or 'execute', not {!r}".format(MODE))

    if MODE == "execute":
        print("\n*** EXECUTE MODE — the real robot will move. ***")
        print("*** Ctrl+C now if that is not what you want. ***\n")
        clock.sleep(3)

    runner = DayRunner()
    try:
        runner.run()
    except KeyboardInterrupt:
        print("\n\nStopped.")
        runner.finish()


if __name__ == "__main__":
    main()
