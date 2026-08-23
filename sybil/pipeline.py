"""
Sybil — from a drawn path to something the robot runs.

WHAT THIS FILE IS FOR
Three jobs:

    1. Save the raw capture — see save_capture(), same folder 301 always
       wrote to.
    2. Call convert() then process() in order — see sybil/convert.py and
       sybil/process.py, which do the actual work. This file just calls
       them, then hands off to lanes/watering in sybil/toolpath.py.
    3. The preview gate — show the viewer, wait for a person, before the
       robot moves. This is the debug-mode machinery main.py uses.

WHAT CHANGED
301 and 302 used to run as two subprocesses per drawing, passing a file
between them. That is gone. convert.py and process.py do the same math
in-process, so fast-forward preview can run the REAL geometry pipeline
every time rather than skipping it — which is the whole point of a
fast-forward test.

301_convert_to_compas_json.py and 302_process_toolpath.py still exist as
standalone scripts for testing a path by hand. Nothing here calls them.

304_send_to_robot.py is untouched by any of this — it has always just
loaded a processed json and run it, however that file was produced.

Lives in the RRC repo only:
    sandskript_sybil_rrc_dev/sybil/pipeline.py
"""

from __future__ import annotations

import json
from datetime import datetime

from sybil import config


# ==========================================================================
# SETTINGS
# ==========================================================================

# --- Preview gate ----------------------------------------------------------
#
# main.py's DEBUG_MODE sets these together — see main.py, not here, for the
# one switch. These exist so main.py has something to set.

SHOW_PREVIEW = False
# True  = open the viewer before a toolpath runs, and wait for the window to
#         be closed. Must be False for an unattended day.

CONFIRM_BEFORE_RUN = False
# True  = also wait for Enter in the terminal before each toolpath.
# False = no pause. Must be False for an unattended day.

PREVIEW_ONLY_FIRST = False
# True  = show the viewer only for the first toolpath of a run.
# False = show it before EVERY toolpath. This is what debug mode means:
#         see where the arm would go before it goes there, every time.

GATE_ROTATION = True
# Whether the watering rotations are gated too, in debug mode.
# True  = yes, every watering path gets a window as well.
# False = skip gating rotations specifically.

# --- Keeping a record --------------------------------------------------------

SAVE_TO_DISK = True
# True  = the raw capture is written to data/in, same as always. convert()
#         and process() write their own outputs to data/compas and
#         data/processed inside process.py.
# False = nothing is written to data/in. process() still writes to
#         data/processed regardless — that file is what 304 needs to find
#         "the newest processed path".

# ==========================================================================


_previewed_once = False


class PipelineError(RuntimeError):
    pass


def _timestamp():
    return datetime.now().strftime("%Y-%m-%d_%H-%M-%S")


# --------------------------------------------------------------------------
# Recording the raw capture
# --------------------------------------------------------------------------

def save_capture(path_data, tile_id=None):
    """Write the raw drawing into data/in, same shape 301 always read.

    Written exactly as it arrived, apart from adding the tile id if it was
    missing. Nothing is reshaped. Returns the base name used for the
    matching compas/processed files, and the folder path.
    """
    name = _timestamp()
    folder = config.IN_DIR / name
    folder.mkdir(parents=True, exist_ok=True)

    data = dict(path_data)
    if tile_id is not None and not data.get("tile_id"):
        data["tile_id"] = tile_id

    (folder / "path.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
    return name, folder


def _save_compas(frames, name, tile_id):
    """Write convert()'s output to data/compas, matching 301's naming."""
    from compas.data import json_dump

    out_dir = config.COMPAS_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "{}_compas.json".format(name)
    json_dump({"frames": frames, "tile_id": tile_id}, out_path)
    return out_path


# --------------------------------------------------------------------------
# convert() + process(), then lanes/watering
# --------------------------------------------------------------------------

def toolpaths_for(path_data, tile_id=None, material="substrate"):
    """A drawn path in, the toolpaths to actually run out.

    Runs convert() then process(), in order — the same two steps 301 and
    302 always did, now as direct calls rather than subprocesses.

    Everything after that happens in sybil/toolpath.py, using process()'s
    own radial-shell math:

        substrate -> several lanes, each a step further out
        water     -> one pass, pulled back toward the centre

    Returns a list of Toolpath.
    """
    from sybil.convert import convert
    from sybil.process import process
    from sybil.toolpath import Toolpath

    strokes = path_data.get("strokes")
    if not strokes:
        raise PipelineError(
            "No 'strokes' in the drawing — nothing to convert. Tracking "
            "should always send projected strokes."
        )

    if SAVE_TO_DISK:
        name, _ = save_capture(path_data, tile_id=tile_id)
    else:
        name = _timestamp()

    frames = convert(strokes)
    _save_compas(frames, name, tile_id)
    print("  [pipeline] convert — {} frames".format(len(frames)), flush=True)

    tweened, processed_path = process(frames, name, tile_id=tile_id)
    print("  [pipeline] process — {} frames -> {}".format(
        len(tweened), processed_path.name), flush=True)

    base = Toolpath(tweened, tile_id=tile_id)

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


# --------------------------------------------------------------------------
# Preview gate
# --------------------------------------------------------------------------

def preview(toolpath, label=""):
    """Show a toolpath in the viewer, as 304 does. Blocks until the window
    is closed — that pause IS the gate."""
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
    simply lets the loop carry on as though the robot had run.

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
    strokes = [[
        {"plane": {"origin": [500 + i * 10, 900, 700 + i * 5],
                   "xaxis": [1, 0, 0], "yaxis": [0, 1, 0]}}
        for i in range(20)
    ]]

    print("--- substrate ---")
    lanes = toolpaths_for({"strokes": strokes}, tile_id="tile_001",
                          material="substrate")
    print("{} lane(s)".format(len(lanes)))

    print("\n--- water ---")
    water = toolpaths_for({"strokes": strokes}, tile_id="tile_001",
                          material="water")
    print("{} pass(es)".format(len(water)))

    print("\npipeline ok")
