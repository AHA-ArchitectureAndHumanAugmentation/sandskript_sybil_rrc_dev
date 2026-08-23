#!/usr/bin/env python3
"""
run_day.py — the exhibition.

WHAT THIS IS
Start it in the morning, leave it running. It reads the clock, decides what
the robot should be doing, and does it:

    before 10:00    waters every tile
    interaction     a visitor draws, the robot sprays it immediately
    maintenance     layers 2, 3, 4 on those drawings, then watering
    after the last  waters every tile again

It never asks you to press Enter. That is the difference between this and
304 — 304 is for running one path by hand, this runs a whole day alone.

HOW TO TRY IT WITHOUT A ROBOT
Leave MODE as "preview" and set FAST_FORWARD to something like 120. The
whole day plays out in a couple of minutes with fake visitors, so you can
watch the window boundaries, the plan A/B decision and the deferred layers
behave before any of it matters.

    python run_day.py

SAFETY
MODE is the only gate between this and a moving robot. Check it before
running. "preview" never opens a ROS connection at all.
"""

import random
import sys
import time as clock
from datetime import datetime, timedelta

from compas.geometry import Frame, Point

from sybil import config, jobs, schedule, tiles
from sybil.executor import PreviewSession, RobotSession, ToolpathExecutor
from sybil.link import Link, LinkError, geometry_from_job
from sybil import pipeline
from sybil.jobs import Job, JobKind, JobStore, new_job_id
from sybil.schedule import DayMode, Phase, Plan, Schedule, WindowState
from sybil.toolpath import Toolpath


# ==========================================================================
# SETTINGS
# ==========================================================================

# --- The only safety gate ------------------------------------------------

DEBUG_MODE = True
# THE ONE SWITCH. True = sit-and-watch mode:
#
#   - the viewer opens before EVERY toolpath, so you see where the
#     arm would go before it goes there
#   - the robot waits for you to press Enter before EVERY toolpath
#   - nothing happens that you did not agree to
#
# This is how you test with the real arm: sit there, look at each path,
# press Enter. It is also how you check the pipeline without a robot.
#
# False = unattended. No viewer, no waiting, the day just runs. This is
# what the exhibition uses — nobody is standing there to press Enter.
#
# It overrides the three gate settings in sybil/pipeline.py, so this is the
# only place you need to change.

MODE = "preview"
# "preview"  Nothing connects to the robot. Every move is printed and
#            timed. Safe to run anywhere, any time.
# "execute"  Connects to ROS and moves the real arm. Everything below is
#            then real.

# --- What to run ---------------------------------------------------------

RUN_ONLY = "interaction"
# Which part of the day to run. Testing one part at a time is much easier
# than watching for a fault somewhere inside eight hours.
#
# "day"           the whole thing, start to finish. Do this once the parts
#                 below all work, to check they join up properly.
#
# "interaction"   one interaction window only. Visitors draw, the robot
#                 sprays layer 1. Stops when the window closes or the cap is
#                 reached. This is the part that needs the tracking program.
#
# "maintenance"   one maintenance window only: layers 2, 3, 4 on the
#                 drawings already on disk, then watering. Needs an
#                 interaction run first, so there is something to work on.
#
# "rotation"      the watering rotation only, once, over every tile. What
#                 happens before opening and after closing.

# --- Time ----------------------------------------------------------------

FAST_FORWARD = 120
# How many times faster than real time the CLOCK runs.
#   1   = real time. Windows last their real 30 and 90 minutes. This is what
#         you want when testing against the tracking program, because its
#         waits are in real seconds — at any higher speed a window closes
#         before tracking has finished answering.
#   120 = a whole day in about five minutes. For checking the shape of a day
#         on its own, with no tracking program attached.
# Ignored when MODE is "execute" — a real day runs at real speed.

PREVIEW_MOTION_SPEED = 60
# How many times faster than real time the PREVIEW ROBOT moves.
# Nothing actually moves in preview, so there is no reason to sit through a
# five minute spray. This is separate from FAST_FORWARD on purpose: the
# robot can be fast while the clock stays real.
#   1  = sleep for as long as the motion would really take.
#   60 = motions finish more or less instantly.
# Ignored when MODE is "execute".

START_AT = "10:00"
# Where in the day to begin, as "HH:MM".
# None in preview mode = start at DAY_START and play the whole day through.
# None in execute mode = start at the real time of day, which is what you
#                        want when actually running the exhibition.
# Set it to "12:20" to jump straight to a maintenance window for testing.

# --- What kind of day ----------------------------------------------------

DAY_MODE = "substrate"
# "substrate"  the normal day: visitors draw, four layers, then watering
# "water"      a rest day: visitors still draw, but the robot traces their
#              line with water. One pass, no layers.
# Overrides DAY_MODE in schedule.py so you can set it here without editing
# two files.

# --- Where drawings come from --------------------------------------------

PATH_SOURCE = "zmq"
# "fake"   made-up drawings appear on their own, for testing without the
#          camera or the tracking program. Uses FAKE_* below.
# "zmq"    real drawings arrive from the tracking program over a socket.
#          Start the tracking side too:  python send_path.py
# they should never be fake but always come from zmq, except for when we use one that is pre-saved and created before the exhibiton manually in rhino. 

FAKE_DRAW_EVERY_S = 200.0
# In "fake" mode, roughly how often a visitor turns up during an interaction
# window. Lower = a busier window that hits the cap sooner.

FAKE_PATH_LENGTH_MM = 1500.0
# How long a made-up drawing is. Matches the 1500 mm the material estimate
# was based on.

# --- Logging -------------------------------------------------------------

SHOW_CLOCK = True
# True = every line is stamped with the simulated time of day. Makes it easy
# to see where a window boundary fell.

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
        """Wait, in day-time seconds. At speed 120 a five minute wait takes
        two and a half real seconds."""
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

        # Default to the beginning of the day rather than the real clock, so
        # a preview run plays the whole day through instead of dropping into
        # the middle of whatever window it happens to be right now.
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
        self.pending_job_id = None
        self.last_action_at = self.clock.now()
        self.phase = None

    # -- logging ----------------------------------------------------------

    def log(self, message, indent=0):
        prefix = "{}  ".format(self.clock.stamp()) if SHOW_CLOCK else ""
        print("{}{}{}".format(prefix, "  " * indent, message), flush=True)

    def banner(self, message):
        print(flush=True)
        self.log("=" * 60)
        self.log(message)
        self.log("=" * 60)

    # -- paths ------------------------------------------------------------

    def fake_drawing(self):
        """A made-up visitor drawing, in place of the camera.

        A gentle arc across the net, in a random spot, so successive
        drawings do not all land on top of each other.
        """
        from sybil.net import net as get_net

        surface = get_net()
        low, high = surface.bounds()

        x = random.uniform(low[0] + 500, high[0] - 500)
        z = random.uniform(low[2] + 500, high[2] - 500)
        span = FAKE_PATH_LENGTH_MM

        points = []
        steps = 15
        for i in range(steps + 1):
            t = i / float(steps)
            points.append(Point(
                x + (t - 0.5) * span,
                (low[1] + high[1]) / 2.0,
                z + 120.0 * (0.5 - abs(t - 0.5)) * 2,
            ))

        frames = [Frame(surface.project(p, 200.0), [1, 0, 0], [0, 1, 0])
                  for p in points]
        return Toolpath(frames)

    def toolpath_for(self, job):
        """Rebuild a Toolpath from a stored job."""
        return Toolpath(job.frames, tile_id=job.tile_id, job_id=job.job_id)

    def await_drawing(self):
        """Wait for a visitor to draw, over the link.

        The full exchange lives here:
            PATH_READY arrives -> pick a tile -> TILE_ASSIGNED goes out
            -> JOB comes back with the path -> build a Toolpath

        Returns None if nothing arrived, or if the path never came back.
        Either way the day loop simply carries on.
        """
        self.announce("idle")

        ready = self.link.poll_path_ready()
        if ready is None:
            return None

        self.log("a drawing arrived — {}".format(ready.get("job_id")))

        job_id = ready.get("job_id")
        if not job_id:
            self.log("a drawing arrived with no job id — ignored", 1)
            return None

        tile = self.pick_a_tile()
        if tile is None:
            self.log("no A tile available — holding", 1)
            self.announce("holding", force=True)
            return None

        material = ("substrate" if self.day_mode is DayMode.SUBSTRATE
                    else "water")
        self.link.tile_assigned(job_id, tile.id, material)
        self.announce("awaiting_job", force=True)

        job = self.link.wait_for_job(job_id)
        if job is None:
            self.log("the path never came back — giving up on this one", 1)
            return None

        # Tracking has projected the drawing onto the tile and written a
        # json. Find it — this refuses rather than inventing geometry.
        try:
            path_data, path_file, points = geometry_from_job(job)
        except LinkError as error:
            self.log("REFUSED — {}".format(error), 1)
            self.link.done(job_id, tile.id, aborted=True, reason=str(error))
            return None

        # 301 converts to COMPAS, 302 tweens it into the robot's reach.
        try:
            toolpath = pipeline.toolpath_from_projected(
                path_data=path_data, path_file=path_file, points=points,
                tile_id=tile.id)
        except Exception as error:
            self.log("pipeline failed — {}".format(error), 1)
            self.link.done(job_id, tile.id, aborted=True, reason=str(error))
            return None

        toolpath.tile_id = tile.id
        toolpath.job_id = job_id

        self.pending_job_id = job_id
        self.pending_tile = tile
        return toolpath

    # -- tile choice ------------------------------------------------------

    def pick_a_tile(self):
        """An A tile that has not had too much substrate today.

        Every day starts from a clean surface, so this only has to look at
        today — no long-term occupancy to track.
        """
        candidates = self.tiles.a_tiles
        if not candidates:
            return None

        used = {}
        for job in self.store.all():
            if job.kind is JobKind.A_SUBSTRATE:
                used[job.tile_id] = used.get(job.tile_id, 0) + 1

        candidates.sort(key=lambda t: used.get(t.id, 0))
        return candidates[0]

    def pick_driest_tile(self):
        """Whichever tile has gone longest without water.

        Used for idle work. Picking by substrate count instead would keep
        choosing the same tile all afternoon, because idle waterings do not
        add substrate.
        """
        candidates = self.tiles.tiles
        if not candidates:
            return None

        last_watered = {}
        for job in self.store.all():
            if job.watered:
                last_watered[job.tile_id] = max(
                    last_watered.get(job.tile_id, ""), job.created)

        # Tiles never watered today come first, then oldest first.
        candidates.sort(key=lambda t: last_watered.get(t.id, ""))
        return candidates[0]

    def announce(self, state, force=False):
        """Tell the tracking program what the robot is doing.

        This drives the capture interlock: a visitor cannot draw while the
        arm is moving, so tracking needs to know the moment it starts.
        """
        if self.link is None:
            return
        window = self.schedule.window_number(self.clock.now())
        self.link.state(
            state, force=force,
            window=window,
            used=self.window_state.used,
            cap=self.window_state.cap,
        )

    # -- running one piece of work ----------------------------------------

    def run_job(self, job, layer=None):
        """Spray one layer of one job, or water it.

        Everything the robot does in a day comes through here, so aborts,
        timing and job records are handled in one place rather than three.
        """
        toolpath = self.toolpath_for(job)
        is_water = job.kind.is_water or layer == "water"

        label = "{} layer {}".format(job.job_id, layer)
        is_rotation = job.source in ("tile_path", "idle")
        if not pipeline.gate(toolpath, label=label, is_rotation=is_rotation):
            self.log("skipped by request", 1)
            return False

        self.announce("executing", force=True)

        try:
            if is_water:
                path = toolpath.with_standoff()
                spray = self.day_mode is DayMode.SUBSTRATE or True
                seconds = self.executor.execute(path, spray=spray, kind="water")
                job.record_water()
                self.log("watered {} on {}".format(job.job_id, job.tile_id), 1)
            else:
                lanes = (toolpath.lanes() if job.kind.uses_lanes else [toolpath])
                seconds = 0.0
                for index, lane in enumerate(lanes):
                    seconds += self.executor.execute(lane, kind="spray")
                job.record_layer(layer, duration_s=seconds)
                self.log("layer {} on {} ({} lane(s), {:.0f} s)".format(
                    layer, job.job_id, len(lanes), seconds), 1)

            self.store.save(job)
            self.last_action_at = self.clock.now()
            if self.link is not None:
                self.link.done(job.job_id, job.tile_id, layer=layer,
                               duration_s=seconds)
            self.announce("idle", force=True)
            return True

        except KeyboardInterrupt:
            raise
        except Exception as error:
            # An abort must still be recorded, or the job silently looks
            # unfinished forever and the last window keeps retrying it.
            job.record_abort(str(error), layer=layer)
            self.store.save(job)
            self.log("ABORTED {} — {}".format(job.job_id, error), 1)
            if self.link is not None:
                self.link.done(job.job_id, job.tile_id, layer=layer,
                               aborted=True, reason=str(error))
            self.announce("idle", force=True)
            return False

    # -- phases -----------------------------------------------------------

    def do_rotation(self, label):
        """Water every tile, once. Morning and evening."""
        self.banner(label)
        every = self.tiles.tiles
        self.log("{} tile(s) to water".format(len(every)))

        # The evening rotation runs after the day's hard stop, so there is no
        # phase left to fit inside. Only the morning one is time boxed.
        time_boxed = self.schedule.phase(self.clock.now()) is Phase.MORNING_WATER

        for tile in every:
            if time_boxed and not self.schedule.fits(
                    schedule.current_estimates()[1], now=self.clock.now()):
                self.log("out of time — {} tile(s) not watered".format(
                    len(every) - every.index(tile)), 1)
                break

            path = self.tile_watering_path(tile)
            if path is None:
                self.log("{} has no path to water along — skipped".format(tile.id), 1)
                continue

            job = Job(job_id=new_job_id(0), tile_id=tile.id,
                      kind=JobKind.B_WATER, frames=path.frames,
                      window=0, source="tile_path")
            self.store.save(job)
            self.run_job(job, layer="water")

    def tile_watering_path(self, tile):
        """The path a tile is watered along.

        B tiles use the Grasshopper toolpath they were substrate-sprayed
        with before the exhibition. A tiles use whatever has been drawn on
        them, or nothing if they are still bare.
        """
        if tile.is_b and tile.has_path:
            return Toolpath.from_json(tile.path_file)

        for job in reversed(self.store.all()):
            if job.tile_id == tile.id and job.frames:
                return Toolpath(job.frames, tile_id=tile.id)
        return None

    def do_interaction(self):
        """Visitors draw. Each drawing is sprayed immediately, layer 1 only."""
        window = self.schedule.window_number(self.clock.now())
        if self.window_state.sync(window):
            self.banner("INTERACTION WINDOW {} — max {} visitors".format(
                window, self.window_state.cap))

        if self.window_state.is_full:
            self.clock.sleep(10)
            return

        # In fake mode a visitor turns up every so often. In zmq mode this
        # is where a PATH_READY message would arrive.
        if PATH_SOURCE == "fake":
            self.clock.sleep(random.uniform(FAKE_DRAW_EVERY_S * 0.5,
                                            FAKE_DRAW_EVERY_S * 1.5))
            if self.schedule.phase(self.clock.now()) is not Phase.INTERACTION:
                return
            drawing = self.fake_drawing()
        else:
            drawing = self.await_drawing()
            if drawing is None:
                return

        # In zmq mode the tile was already chosen and announced when the
        # path was requested, so reuse it rather than picking a second time.
        tile = getattr(self, "pending_tile", None) or self.pick_a_tile()
        self.pending_tile = None
        if tile is None:
            self.log("no A tile available — holding", 1)
            self.announce("holding", force=True)
            self.clock.sleep(30)
            return

        kind = (JobKind.A_SUBSTRATE if self.day_mode is DayMode.SUBSTRATE
                else JobKind.A_WATER)

        job = Job(job_id=new_job_id(window), tile_id=tile.id, kind=kind,
                  frames=drawing.frames, window=window, source="drawn")
        self.store.save(job)

        self.log("visitor {} of {} drew — tile {}".format(
            self.window_state.used + 1, self.window_state.cap, tile.id))

        if kind is JobKind.A_SUBSTRATE:
            self.run_job(job, layer=1)
        else:
            self.run_job(job, layer="water")

        self.window_state.record(job.job_id)

    def do_maintenance(self):
        """Layers 2, 3, 4 on this window's drawings, then all the watering."""
        window = self.schedule.window_number(self.clock.now())

        if self.phase is not Phase.MAINTENANCE:
            self.banner("MAINTENANCE WINDOW {}".format(window))

            a_jobs = self.store.needing_layers(window=window)
            b_tiles = self.tiles.b_tiles_for_window(window)

            plan = self.schedule.plan_for(len(a_jobs), len(b_tiles),
                                          now=self.clock.now())
            self.log("{} drawing(s), {} B tile(s) — plan {}".format(
                len(a_jobs), len(b_tiles), plan.value.upper()))
            if plan is Plan.SHORT:
                self.log("layer 4 will be deferred to the last window", 1)

            self.run_maintenance(window, plan)
            return

        self.idle()

    def run_maintenance(self, window, plan):
        """Round robin: every job gets layer 2, then every job gets layer 3.

        Doing it this way rather than finishing one job at a time gives each
        layer time to dry before the next one lands on it, without any
        explicit waiting.
        """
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

        # Watering always runs last, so the air setting changes once.
        self.log("watering")
        for job in self.store.needing_water(window=window):
            self.run_job(job, layer="water")

        for tile in self.tiles.b_tiles_for_window(window):
            path = self.tile_watering_path(tile)
            if path is None:
                continue
            job = Job(job_id=new_job_id(window), tile_id=tile.id,
                      kind=JobKind.B_WATER, frames=path.frames,
                      window=window, source="tile_path")
            self.store.save(job)
            self.run_job(job, layer="water")

        # The last window has nothing after it, so it sweeps up whatever
        # earlier windows ran out of time for.
        if window == len(self.schedule.windows):
            # Every job still owing a layer, from any window — not only the
            # ones explicitly deferred. A short plan does not mark layer 4
            # as deferred, it simply never does it, so those jobs would
            # otherwise sit unfinished while the robot idled.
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
        """Nothing to do. Keep the arm moving so the piece does not look
        broken, but not too eagerly."""
        quiet = (self.clock.now() - self.last_action_at).total_seconds()
        if quiet < schedule.IDLE_TIMEOUT_S:
            self.clock.sleep(15)
            return

        action = schedule.idle_action_for(self.day_mode)
        if action == "none":
            self.clock.sleep(30)
            return

        tile = self.pick_driest_tile()
        path = self.tile_watering_path(tile) if tile else None
        if path is None:
            self.clock.sleep(30)
            return

        self.log("idle — {} on {}".format(action, tile.id))
        job = Job(job_id=new_job_id(0), tile_id=tile.id,
                  kind=JobKind.B_WATER, frames=path.frames,
                  window=0, source="idle")
        self.store.save(job)
        self.run_job(job, layer="water")

    # -- the loop ---------------------------------------------------------

    def run_part(self):
        """Run one part of the day on its own, then stop.

        Each part is the SAME code the full day uses — not a copy — so
        anything that works here works there.
        """
        if RUN_ONLY == "rotation":
            self.do_rotation("WATERING ROTATION")
            return

        if RUN_ONLY == "interaction":
            window = self.schedule.window_number(self.clock.now()) or 1
            self.window_state.sync(window)
            self.banner("INTERACTION WINDOW {} — max {} visitors".format(
                window, self.window_state.cap))
            self.log("waiting for drawings. Ctrl+C to stop.")

            while not self.window_state.is_full:
                if self.schedule.phase(self.clock.now()) is not Phase.INTERACTION:
                    self.log("the window closed")
                    break
                self.do_interaction()

            if self.window_state.is_full:
                self.log("window full — {} drawing(s) done".format(
                    self.window_state.used))
            return

        if RUN_ONLY == "maintenance":
            window = self.schedule.window_number(self.clock.now()) or 1
            jobs_due = self.store.needing_layers()
            water_due = self.store.needing_water()

            if not jobs_due and not water_due:
                self.banner("NOTHING TO MAINTAIN")
                self.log("No drawings on disk for today.")
                self.log("Run RUN_ONLY = \"interaction\" first, so there is")
                self.log("something for this to work on.")
                return

            self.banner("MAINTENANCE WINDOW {}".format(window))
            b_tiles = self.tiles.b_tiles_for_window(window)
            plan = self.schedule.plan_for(len(jobs_due), len(b_tiles),
                                          now=self.clock.now())
            self.log("{} drawing(s), {} B tile(s) — plan {}".format(
                len(jobs_due), len(b_tiles), plan.value.upper()))
            self.run_maintenance(window, plan)
            return

        raise ValueError(
            "RUN_ONLY must be day, interaction, maintenance or rotation — "
            "not {!r}".format(RUN_ONLY))

    def run(self):
        self.banner("SYBIL — {} day, {} mode".format(
            self.day_mode.value.upper(), MODE.upper()))
        self.schedule.describe()
        print()
        self.tiles.describe()

        # The preview session must run at the same speed as the day clock,
        # or a fast-forwarded day still spends real minutes on every spray.
        if MODE == "preview":
            session = PreviewSession(
                time_scale=1.0 / max(1.0, float(PREVIEW_MOTION_SPEED)))
        else:
            session = RobotSession()

        if PATH_SOURCE == "zmq":
            self.link = Link()
            self.link.__enter__()

        with session:
            self.session = session
            self.executor = ToolpathExecutor(session)
            self.executor.setup()

            if RUN_ONLY != "day":
                self.run_part()
                if self.link is not None:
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
                    if evening_done:
                        break
                    # With a hard stop set, the day goes straight from the
                    # last maintenance window to CLOSED. The evening
                    # watering still has to happen, so it runs here.
                    if morning_done:
                        self.do_rotation("EVENING WATERING")
                        evening_done = True
                        continue
                    break

                if phase is Phase.MORNING_WATER:
                    if not morning_done:
                        self.do_rotation("MORNING WATERING")
                        morning_done = True
                    else:
                        self.idle()

                elif phase is Phase.INTERACTION:
                    self.do_interaction()

                elif phase is Phase.MAINTENANCE:
                    self.do_maintenance()

                elif phase is Phase.EVENING_WATER:
                    if not evening_done:
                        self.do_rotation("EVENING WATERING")
                        evening_done = True
                    else:
                        self.clock.sleep(60)

                else:
                    self.clock.sleep(60)

                # A drawing can arrive at any time, including outside an
                # interaction window. Answer it rather than letting tracking
                # sit there timing out with no idea why.
                if self.link is not None and phase is not Phase.INTERACTION:
                    stray = self.link.poll_path_ready()
                    if stray is not None:
                        self.log("a drawing arrived during {} — not accepting "
                                 "right now".format(phase.value))
                        self.announce("holding", force=True)

                self.phase = phase

        if self.link is not None:
            self.link.__exit__(None, None, None)
            self.link = None

        self.finish()

    def finish(self):
        self.banner("DAY COMPLETE")
        self.store.summary()
        print()
        schedule.timings().describe()


def apply_debug_mode():
    """Turn DEBUG_MODE into the individual gate settings.

    Keeping them in one place means there is no way to leave the viewer on
    by accident on opening morning, or to forget to turn it on for a first
    robot test.
    """
    pipeline.SHOW_PREVIEW = DEBUG_MODE
    pipeline.CONFIRM_BEFORE_RUN = DEBUG_MODE
    pipeline.PREVIEW_ONLY_FIRST = False
    pipeline.GATE_ROTATION = DEBUG_MODE
    # Every toolpath, no exceptions. Watering included. The whole point of
    # debug mode is seeing where the arm would go before it goes there, and a
    # watering path can be wrong exactly like any other.

    if RUN_ONLY != "day":
        print("\nRunning ONE PART only: {}".format(RUN_ONLY.upper()))
        print("Set RUN_ONLY = \"day\" for the whole thing.")

    if DEBUG_MODE:
        print("\n" + "=" * 60)
        print("DEBUG MODE — you are in control")
        print("=" * 60)
        print("  The viewer opens before EVERY toolpath.")
        print("  The robot waits for Enter before every toolpath.")
        print("  Press 's' instead of Enter to skip one.")
        print("  Set DEBUG_MODE = False at the top of main.py to run alone.")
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
