#!/usr/bin/env python3
"""
304_send_to_robot.py

Runs ONE processed toolpath on the GoFa, by hand. This is the tool for
"does this path work" — you sit there, look at the preview, close the
window, and it runs.

The exhibition is main.py. This stays for testing, and always will.

WHAT CHANGED
The robot code and the Toolpath class used to live in this file. They now
live in sybil/, so this script and main.py share one copy:

    sybil/executor.py   RobotSession, PreviewSession, ToolpathExecutor
    sybil/toolpath.py   Toolpath, lanes, standoff
    sybil/config.py     HOME_CONFIG, speeds, tool, work object

Nothing about using this script has changed. Same toggles below, same
preview-then-run behaviour, same staged TEST_STEP.

Pipeline: 301_convert_to_compas_json.py -> 302_process_toolpath.py -> this
"""

from pathlib import Path
import sys

from fixed_geometry import SPHERE_CENTER, SAFETY_RADIUS
from robot_kinematics import forward_kinematics
from view_utils import show_comparison

from sybil import config
from sybil.executor import PreviewSession, RobotSession, ToolpathExecutor
from sybil.toolpath import Toolpath

# compas_rrc is NOT imported here. sybil/executor.py imports it only when a
# real robot session is opened, so preview mode works on any machine.


# ==========================================================================
# SETTINGS
# ==========================================================================

# --- The only safety gate ------------------------------------------------

MODE = "preview"
# "preview"  Shows the toolpath in the viewer. NO robot connection is
#            attempted at all.
# "execute"  Shows the SAME viewer first; once you close that window, THEN
#            connects to ROS and runs the staged TEST_STEP below.

TEST_STEP = 5
# How far to go. Each step includes the ones before it.
#   0  talk to the controller
#   1  read the current position
#   2  move to HOME
#   3  move to the safe frame above the path
#   4  move to the first frame of the path
#   5  spray the whole path and come home
# Use a low number on a path you do not trust yet.

# --- What is being sprayed -----------------------------------------------

SPRAY_TYPE = "water"
# "water" or "substrate". Recorded with the run, so tile history is right.

SPRAY = True
# True  = pump and valve on, material comes out.
# False = the identical motion with everything closed. For checking reach
#         and timing without using material or wetting the net.

USE_LANES = False
# False = spray the path once, exactly as processed. This is what this
#         script has always done.
# True  = also spray the stepped copies, as the exhibition does, so you can
#         see what four lanes actually look like before committing to it.

# --- Orientation ---------------------------------------------------------

ORIENTATION_MODE = "radial"
# "fixed"   every frame locked to the robot's live orientation at HOME.
#           Avoids the wrist twisting along the path.
# "radial"  each frame keeps its own orientation from 302's tween.

# --- Recording -----------------------------------------------------------

RECORD_RUN = False
# True  = write this run into the day's job records, as if the exhibition
#         had done it.
# False = run it and record nothing. Correct for testing.
#
# LEAVE THIS FALSE unless you mean it. Recording test runs makes the
# exhibition think tiles have been sprayed when they have not.

# ==========================================================================


def latest_processed_path():
    files = sorted(config.PROCESSED_DIR.glob("*_processed.json"),
                   key=lambda p: p.stat().st_mtime)
    if not files:
        raise FileNotFoundError(
            "No processed files in {}".format(config.PROCESSED_DIR))
    return files[-1]


def show_preview(toolpath):
    """The viewer, with the home position worked out offline.

    Blocks until the window is closed. In execute mode, that closing IS the
    gate — nothing touches the robot until someone has looked at this.
    """
    padded = toolpath.with_approach_and_retract()

    home_frame = None
    try:
        home_frame = forward_kinematics(config.HOME_URDF_PATH, config.HOME_CONFIG)
    except Exception as error:
        print("Could not compute the home frame:", error)

    show_comparison(
        padded.frames, padded.frames,
        sphere_center=SPHERE_CENTER, safety_radius=SAFETY_RADIUS,
        home_frame=home_frame,
    )


def describe(toolpath, source):
    print("\nToolpath")
    print("  file:    ", source.name)
    print("  frames:  ", len(toolpath))
    print("  length:  ", "{:.0f} mm".format(toolpath.length))
    print("  tile:    ", toolpath.tile_id)
    print("  first:   ", toolpath.first.point)
    print("  last:    ", toolpath.last.point)


def record_run(toolpath, duration_s):
    """Write this run into the day's records, if asked."""
    if not RECORD_RUN:
        return

    from sybil.jobs import Job, JobKind, JobStore, new_job_id

    kind = (JobKind.A_SUBSTRATE if SPRAY_TYPE == "substrate"
            else JobKind.A_WATER)
    store = JobStore()
    job = Job(job_id=new_job_id(0), tile_id=toolpath.tile_id, kind=kind,
              frames=toolpath.frames, window=0, source="304")
    if kind is JobKind.A_SUBSTRATE:
        job.record_layer(1, duration_s=duration_s)
    else:
        job.record_water()
    store.save(job)
    print("\nRecorded as {}".format(job.job_id))


def run_staged(executor, toolpath):
    """The staged TEST_STEP behaviour, as before.

    setup() covers steps 0 to 2 — talking to the controller, reading the
    position, tool and work object, moving to HOME.
    """
    print("\nTEST_STEP:", TEST_STEP)

    if TEST_STEP < 0 or TEST_STEP > 5:
        raise ValueError("TEST_STEP must be between 0 and 5.")

    executor.setup()
    if TEST_STEP <= 2:
        print("Stopped after HOME, as asked.")
        return 0.0

    # Lock the orientation to the robot's live pose, once it is at HOME.
    if ORIENTATION_MODE == "fixed":
        home_frame = executor.session.get_frame()
        print("\nLocking every frame to HOME's live orientation.")
        toolpath = toolpath.with_fixed_orientation(home_frame)
    elif ORIENTATION_MODE != "radial":
        raise ValueError(
            "Unknown ORIENTATION_MODE: {!r} — use 'fixed' or 'radial'.".format(
                ORIENTATION_MODE))

    session = executor.session

    if TEST_STEP == 3:
        safe = toolpath.safe_frame(toolpath.first)
        session.say("Moving to safe toolpath frame")
        session.move_to_frame(safe, config.APPROACH_SPEED, "safe frame")
        print("Stopped at the safe frame, as asked.")
        return 0.0

    if TEST_STEP == 4:
        safe = toolpath.safe_frame(toolpath.first)
        session.move_to_frame(safe, config.APPROACH_SPEED, "safe frame")
        session.move_to_frame(toolpath.first, config.APPROACH_SPEED, "first frame")
        print("Stopped at the first frame, as asked.")
        return 0.0

    paths = toolpath.lanes() if USE_LANES else [toolpath]
    if USE_LANES:
        print("\n{} lanes.".format(len(paths)))

    total = 0.0
    for index, path in enumerate(paths):
        if len(paths) > 1:
            print("\n--- lane {} of {} ---".format(index + 1, len(paths)))
        total += executor.execute(path, spray=SPRAY,
                                  kind="water" if SPRAY_TYPE == "water" else "spray")
    return total


def main():
    source = Path(sys.argv[1]) if len(sys.argv) > 1 else latest_processed_path()
    toolpath = Toolpath.from_json(source)
    describe(toolpath, source)

    if MODE not in ("preview", "execute"):
        raise ValueError("Unknown MODE: {!r} — use 'preview' or 'execute'.".format(MODE))

    if MODE == "preview":
        print("\n=== PREVIEW — no robot connection will be made ===")
        show_preview(toolpath)
        with PreviewSession() as session:
            executor = ToolpathExecutor(session)
            run_staged(executor, toolpath)
        return

    print("\n=== EXECUTE — close the viewer window to run on the robot ===")
    show_preview(toolpath)

    if not SPRAY:
        print("\nSPRAY is False — the motion runs dry, nothing comes out.")

    print("\n=== Connecting to the robot ===")
    try:
        with RobotSession() as session:
            executor = ToolpathExecutor(session)
            duration = run_staged(executor, toolpath)

        if TEST_STEP == 5:
            record_run(toolpath, duration)

        print("\n=== COMPLETED ===")

    except KeyboardInterrupt:
        print("\nStopped by hand.")
    except Exception as error:
        print("\nFAILED:", type(error).__name__, error, flush=True)


if __name__ == "__main__":
    main()
