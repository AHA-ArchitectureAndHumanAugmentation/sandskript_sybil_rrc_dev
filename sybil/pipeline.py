"""
Sybil — the path pipeline, and the preview gate.

WHAT THIS FILE IS FOR
Two things the exhibition must not skip.

1. A drawing has to go through the SAME processing as always:

       raw points  ->  301  ->  compas json  ->  302  ->  processed json

   301 converts to COMPAS geometry. 302 does the tweening, projects the
   path onto its tile and keeps it inside the robot's reach. None of that
   is optional, and none of it should be reimplemented here — the exhibition
   calls the same scripts you have been testing with all along.

2. A preview gate, as in 304: show the toolpath in the viewer and wait for
   someone to close the window before the robot moves.

Lives in the RRC repo only:
    sandskript_sybil_rrc_dev/sybil/pipeline.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from sybil import config


# ==========================================================================
# SETTINGS
# ==========================================================================

# --- The pipeline scripts ------------------------------------------------

CONVERT_SCRIPT = "301_convert_to_compas_json.py"
# Turns a raw capture into COMPAS geometry.

PROCESS_SCRIPT = "302_process_toolpath.py"
# Tweening, projection onto the tile, reach radius. The important one.

PIPELINE_TIMEOUT_S = 120.0
# How long to allow the two scripts before giving up on a drawing.
# Generous: a slow projection is better than a lost visitor. If it times
# out, that drawing is abandoned and the robot carries on.

# --- Lanes ---------------------------------------------------------------
#
# Lanes and watering do NOT happen before 301/302 any more, and 302 is never
# asked to tween onto a different radius for them. 301 and 302 run ONCE per
# drawing, exactly as they always have, with no arguments beyond the file.
#
# Everything after that — lane stepping, the watering standoff — happens on
# 302's OWN OUTPUT, in sybil/toolpath.py, using 302's own radial-shell math
# (same SPHERE_CENTER, same SAFETY_RADIUS clamp). One place does that job,
# not two. See LANE_COUNT, LANE_OFFSET_MM, WATER_STANDOFF_MM in toolpath.py.
# Set to None to water from the same distance as spraying.

# --- Preview gate --------------------------------------------------------

SHOW_PREVIEW = False
# Also controls 302's own viewer: when this is False, SYBIL_NO_VIEWER=1 is
# set in its environment so it does not stop and wait for a window to be
# closed. See the note at the bottom of this file.
#
# True  = open the viewer before every toolpath and wait for the window to
#         be closed before the robot moves. This is 304's behaviour, and it
#         is what you want the first time the real arm runs a new path.
# False = no viewer, no waiting. Required for an unattended exhibition day —
#         nobody is there to close windows.

CONFIRM_BEFORE_RUN = False
# True  = also wait for Enter in the terminal before each toolpath.
#         Belt and braces on top of the viewer.
# False = no pause.
#
# BOTH of these must be False for a real exhibition day, or the robot stops
# and waits for a person who is not there.

PREVIEW_ONLY_FIRST = False
# True  = show the viewer only for the FIRST toolpath of a run, then let the
#         rest through. For a quick sanity check of the geometry.
# False = show it before EVERY toolpath. This is what debug mode is for:
#         you look at each path, close the window, and it runs.

GATE_ROTATION = True
# Whether the watering rotations are gated too.
# True  = yes. EVERY toolpath opens the viewer, watering included. A watering
#         path can be wrong exactly like any other, and debug mode exists to
#         see where the arm would go before it goes there.
#         Note the morning rotation is one window per tile — 25 tiles, 25
#         windows. That is the cost of checking all of them.
# False = skip the rotations, gate only the drawn paths.
#
# Debug mode in main.py sets this to True. Change it there, not here.

# ==========================================================================


_previewed_once = False


class PipelineError(RuntimeError):
    pass


def _timestamp():
    return datetime.now().strftime("%Y-%m-%d_%H-%M-%S")


def save_capture(points, tile_id=None):
    """Write raw drawn points where 301 expects to find them.

    Same shape as the captures that arrive from tracking today, so the
    scripts cannot tell the difference.
    """
    folder = config.IN_DIR / _timestamp()
    folder.mkdir(parents=True, exist_ok=True)

    payload = {"points": [list(p) for p in points]}
    if tile_id is not None:
        payload["tile_id"] = tile_id

    target = folder / "path.json"
    target.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return target


def compas_path_for(capture):
    """Where 301 writes its output for a given capture.

    301 names it after the capture's folder:
        data/in/<TS>/path.json  ->  data/compas/<TS>_compas.json
    """
    return config.COMPAS_DIR / "{}_compas.json".format(capture.parent.name)


def processed_path_for(capture):
    """Where 302 writes its output.

    302 strips "_compas" from the name it is given:
        data/compas/<TS>_compas.json  ->  data/processed/<TS>_processed.json
    """
    return config.PROCESSED_DIR / "{}_processed.json".format(capture.parent.name)


def _run(script, argument):
    """Run one pipeline script and wait for it."""
    path = config.REPO_ROOT / script
    if not path.exists():
        raise PipelineError("Pipeline script not found: {}".format(path))

    # 302 opens the viewer at the end of every run and blocks until the
    # window is closed. Fine by hand, fatal unattended — so tell it not to.
    environment = dict(os.environ)
    if not SHOW_PREVIEW:
        environment["SYBIL_NO_VIEWER"] = "1"

    result = subprocess.run(
        [sys.executable, str(path), str(argument)],
        cwd=str(config.REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=PIPELINE_TIMEOUT_S,
        env=environment,
    )

    if result.returncode != 0:
        tail = (result.stderr or result.stdout or "").strip().splitlines()
        detail = tail[-1] if tail else "no output"
        raise PipelineError("{} failed: {}".format(script, detail))

    return result


def newest_processed(after=None):
    """The most recently written processed file.

    `after` is a timestamp — used to be sure the file found is the one this
    run produced, not a leftover from an earlier one.
    """
    files = sorted(config.PROCESSED_DIR.glob("*_processed.json"),
                   key=lambda p: p.stat().st_mtime)
    if not files:
        return None

    newest = files[-1]
    if after is not None and newest.stat().st_mtime < after:
        return None
    return newest


def process_drawing(points, tile_id=None):
    """Points in, processed file out. Convenience wrapper around the two
    scripts, used when geometry arrives inline rather than as a file."""
    capture = save_capture(points, tile_id=tile_id)
    print("  [pipeline] captured {} point(s) -> {}".format(
        len(points), capture.parent.name), flush=True)
    return run_301_302(capture)


def run_301_302(capture):
    """Run the two scripts on a capture, exactly as running them by hand.

    Nothing is reimplemented here. If the tweening needs changing it changes
    in 302, and the exhibition picks it up.
    """
    started = time.time() - 1.0     # a second of slack for clock rounding

    # 301 takes the raw capture.
    _run(CONVERT_SCRIPT, capture)
    compas_file = compas_path_for(capture)
    if not compas_file.exists():
        raise PipelineError("301 produced no file at {}".format(compas_file))
    print("  [pipeline] 301 -> {}".format(compas_file.name), flush=True)

    # 302 takes 301's OUTPUT, not the raw capture. It does the tweening that
    # pulls the path into the robot's reach. It runs with its OWN settings —
    # nothing here overrides them.
    _run(PROCESS_SCRIPT, compas_file)
    processed = processed_path_for(capture)
    if not processed.exists():
        # Fall back to whatever 302 wrote most recently, in case its naming
        # ever changes.
        processed = newest_processed(after=started)
    if processed is None or not processed.exists():
        raise PipelineError(
            "302 produced no file in {}".format(config.PROCESSED_DIR))
    print("  [pipeline] 302 -> {}".format(processed.name), flush=True)

    return processed


def toolpath_from_drawing(points, tile_id=None):
    """Projected points in, a ready Toolpath out."""
    from sybil.toolpath import Toolpath

    processed = process_drawing(points, tile_id=tile_id)
    toolpath = Toolpath.from_json(processed)
    print("  [pipeline] {} frame(s), {:.0f} mm".format(
        len(toolpath), toolpath.length), flush=True)
    return toolpath


def toolpath_from_projected(path_data=None, path_file=None, points=None,
                            tile_id=None):
    """A path tracking has already projected onto its tile, ready to run.

    Tracking writes a json; this takes it through 301 and 302.

        path_file   the json tracking wrote. Used directly, so nothing is
                    re-encoded on the way in.
        points      the same geometry sent inline instead, when the two
                    programs cannot see the same folder.

    Nothing is projected here. That already happened, on the tracking side,
    onto the tile this job was assigned.
    """
    from sybil.toolpath import Toolpath

    if path_data is not None:
        capture = write_capture(path_data, tile_id=tile_id)
    elif path_file is not None:
        capture = adopt_capture(Path(path_file), tile_id=tile_id)
    elif points:
        capture = save_capture(points, tile_id=tile_id)
    else:
        raise PipelineError("Nothing to process: the JOB carried no geometry.")

    processed = run_301_302(capture)
    toolpath = Toolpath.from_json(processed)
    print("  [pipeline] {} frame(s), {:.0f} mm".format(
        len(toolpath), toolpath.length), flush=True)
    return toolpath


def write_capture(path_data, tile_id=None):
    """Write the json tracking sent into data/in, where 301 looks for it.

    Written exactly as it arrived, apart from adding the tile id if tracking
    left it out. Nothing is reshaped: whatever tracking produced is what 301
    reads, so the two cannot quietly disagree about the format.
    """
    folder = config.IN_DIR / _timestamp()
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "path.json"

    data = dict(path_data)
    if tile_id is not None and not data.get("tile_id"):
        data["tile_id"] = tile_id

    target.write_text(json.dumps(data, indent=2), encoding="utf-8")

    strokes = data.get("strokes")
    detail = ("{} stroke(s)".format(len(strokes)) if strokes
              else "{} key(s)".format(len(data)))
    print("  [pipeline] received {} -> {}".format(detail, folder.name), flush=True)
    return target


def adopt_capture(source, tile_id=None):
    """Copy tracking's json into data/in, where 301 expects to find it.

    Copied rather than read and rewritten, so whatever tracking produced
    reaches 301 byte for byte.
    """
    folder = config.IN_DIR / _timestamp()
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "path.json"

    raw = source.read_text(encoding="utf-8")

    # Add the tile id if tracking did not include it — 301 and 302 pass it
    # along, and the executor needs to know which tile this belongs to.
    if tile_id is not None:
        try:
            data = json.loads(raw)
            if isinstance(data, dict) and not data.get("tile_id"):
                data["tile_id"] = tile_id
                raw = json.dumps(data, indent=2)
        except ValueError:
            pass   # not plain json — pass it through untouched

    target.write_text(raw, encoding="utf-8")
    print("  [pipeline] adopted {} -> {}".format(source.name, folder.name),
          flush=True)
    return target


# --------------------------------------------------------------------------
# Preview gate
# --------------------------------------------------------------------------

def preview(toolpath, label=""):
    """Show a toolpath in the viewer, as 304 does.

    Blocks until the window is closed. That pause IS the gate — nothing
    moves until a person has looked at it.
    """
    global _previewed_once

    if not SHOW_PREVIEW:
        return True
    if PREVIEW_ONLY_FIRST and _previewed_once:
        return True

    try:
        from robot_kinematics import forward_kinematics
        from view_utils import show_comparison
        from fixed_geometry import SPHERE_CENTER, SAFETY_RADIUS
    except ImportError as error:
        print("  [preview] viewer unavailable: {}".format(error), flush=True)
        return True

    padded = toolpath.with_approach_and_retract()

    home_frame = None
    try:
        home_frame = forward_kinematics(config.HOME_URDF_PATH, config.HOME_CONFIG)
    except Exception as error:
        print("  [preview] no home frame: {}".format(error), flush=True)

    print("\n  [preview] showing {} — close the window to continue".format(
        label or "toolpath"), flush=True)

    show_comparison(
        padded.frames, padded.frames,
        sphere_center=SPHERE_CENTER, safety_radius=SAFETY_RADIUS,
        home_frame=home_frame,
    )

    _previewed_once = True
    return True


def confirm(label=""):
    """Wait for Enter before moving. Returns False if the person declines."""
    if not CONFIRM_BEFORE_RUN:
        return True

    answer = input("\n  >>> Run {}?  [Enter = go, s = skip] ".format(
        label or "this toolpath"))
    if answer.strip().lower().startswith("s"):
        print("  skipped.", flush=True)
        return False
    return True


def gate(toolpath, label="", is_rotation=False):
    """Both checks, in order: look at it, then agree to it.

    In preview mode nothing moves, so closing the window and pressing Enter
    simply lets the loop carry on as though the robot had run — which is
    exactly what you want when checking the shape of a day.

    Returns True if the robot should go ahead.
    """
    if is_rotation and not GATE_ROTATION:
        return True

    preview(toolpath, label=label)
    return confirm(label=label)


def reset_preview():
    """Forget that a preview has been shown, so the next one appears again."""
    global _previewed_once
    _previewed_once = False


# --------------------------------------------------------------------------
# Check: python -m sybil.pipeline
# --------------------------------------------------------------------------

if __name__ == "__main__":
    print("Pipeline settings")
    print("  convert script: {}".format(CONVERT_SCRIPT))
    print("  process script: {}".format(PROCESS_SCRIPT))
    print("  show preview:   {}".format(SHOW_PREVIEW))
    print("  confirm:        {}".format(CONFIRM_BEFORE_RUN))
    print()

    for script in (CONVERT_SCRIPT, PROCESS_SCRIPT):
        path = config.REPO_ROOT / script
        print("  {}  {}".format("ok     " if path.exists() else "MISSING", script))

    print()
    print("  data/in        {}".format("ok" if config.IN_DIR.exists() else "MISSING"))
    print("  data/processed {}".format(
        "ok" if config.PROCESSED_DIR.exists() else "MISSING"))

    existing = sorted(config.PROCESSED_DIR.glob("*_processed.json"))
    print("  {} processed file(s) already there".format(len(existing)))
    if existing:
        print("  newest: {}".format(existing[-1].name))


# --------------------------------------------------------------------------
# NOTE — the three lines 302 needs
#
# 302_process_toolpath.py ends with show_comparison(...), which opens the
# viewer and blocks until the window is closed. Run by hand that is exactly
# right. Run unattended it stops the robot at the first drawing of the day,
# waiting for a window nobody will close.
#
# Add this near the top of 302_process_toolpath.py:
#
#     import os
#     SHOW_VIEWER = not os.environ.get("SYBIL_NO_VIEWER")
#
# and wrap the call at the end of main():
#
#     if SHOW_VIEWER:
#         show_comparison(
#             original_frames, tweened,
#             sphere_center=SPHERE_CENTER, target_radius=TARGET_RADIUS,
#             safety_radius=SAFETY_RADIUS,
#         )
#
# Run by hand, nothing changes — the viewer still opens. Only this pipeline
# sets the variable, and only when the preview gate is off.
# --------------------------------------------------------------------------


def toolpaths_for(path_data, tile_id=None, material="substrate"):
    """A drawn path in, the toolpaths to actually run out.

    301 and 302 run ONCE — 302 does exactly what it has always done: tween
    the path into the robot's reach, frames radiating from SPHERE_CENTER.

    Everything else happens on that result, in sybil/toolpath.py, using
    302's own radial-shell math:

        substrate -> several lanes, each a step further out
        water     -> one pass, pulled back toward the centre

    Returns a list of Toolpath.
    """
    from sybil.toolpath import Toolpath

    capture = write_capture(path_data, tile_id=tile_id)
    processed = run_301_302(capture)
    base = Toolpath.from_json(processed)
    base.tile_id = tile_id

    if material == "water":
        toolpaths = [base.with_standoff()]
    else:
        toolpaths = base.lanes()

    for index, toolpath in enumerate(toolpaths):
        detail = ("lane {} of {}".format(index + 1, len(toolpaths))
                  if len(toolpaths) > 1 else material)
        print("  [pipeline] {} — {} frames, {:.0f} mm".format(
            detail, len(toolpath), toolpath.length), flush=True)

    return toolpaths
