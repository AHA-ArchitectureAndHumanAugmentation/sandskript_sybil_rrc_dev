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
import subprocess
import sys
from datetime import datetime

from pathlib import Path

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

def _strokes_from(path_data=None, path_file=None, points=None):
    """Whatever geometry a JOB carried, turned into the strokes shape
    convert() expects. Exactly one of the three arguments is set — see
    sybil/link.py geometry_from_job(), which is what produces them."""
    if path_data is not None:
        strokes = path_data.get("strokes")
        if not strokes:
            raise PipelineError(
                "No 'strokes' in the drawing — nothing to convert. "
                "Tracking should always send projected strokes."
            )
        return strokes, path_data

    if path_file is not None:
        data = json.loads(Path(path_file).read_text(encoding="utf-8"))
        strokes = data.get("strokes")
        if not strokes:
            raise PipelineError(
                "No 'strokes' in {} — nothing to convert.".format(path_file)
            )
        return strokes, data

    if points:
        # Bare points, no orientation given. Built as a single stroke with
        # a level plane at each point — a fallback only, since a JOB is
        # meant to arrive already projected with real orientations.
        stroke = [{"plane": {"origin": list(p), "xaxis": [1, 0, 0],
                             "yaxis": [0, 1, 0]}} for p in points]
        return [stroke], {"strokes": [stroke]}

    raise PipelineError("No geometry given — need path_data, path_file, or points.")


def toolpath_from_projected(path_data=None, path_file=None, points=None,
                            tile_id=None):
    """A JOB's geometry in, ONE base Toolpath out — converted and tweened,
    lanes and watering standoff NOT yet applied.

    Runs convert() then process(), in order — the same two steps 301 and
    302 always did, now as direct calls rather than subprocesses.

    Deciding how many lanes to spray, and when, is main.py's job: layer 1
    sprays this base path once, live, while the visitor watches; later
    layers each spray one shifted lane of it, in maintenance. That decision
    does not belong here.
    """
    from sybil.convert import convert
    from sybil.process import process
    from sybil.toolpath import Toolpath

    strokes, full_data = _strokes_from(path_data, path_file, points)

    if SAVE_TO_DISK:
        name, _ = save_capture(full_data, tile_id=tile_id)
    else:
        name = _timestamp()

    frames = convert(strokes)
    _save_compas(frames, name, tile_id)
    print("  [pipeline] convert — {} frames".format(len(frames)), flush=True)

    tweened, processed_path = process(frames, name, tile_id=tile_id)
    print("  [pipeline] process — {} frames -> {}".format(
        len(tweened), processed_path.name), flush=True)

    return Toolpath(tweened, tile_id=tile_id)


# --------------------------------------------------------------------------
# Preview gate
# --------------------------------------------------------------------------

def preview(toolpath, label="", context=None):
    """Show a toolpath in the viewer — in its OWN subprocess, one per call.

    context, if given, is a list of earlier Toolpaths to show alongside the
    current one — e.g. lane 0 and lane 1, greyed out, while lane 2 is shown
    dark. Lets you see each new lane land relative to what has already been
    sprayed, instead of one shape in isolation every time.

    A second compas_viewer window opened inside an already-running process
    can hang silently: no window, no error, RRC just stops. Each preview
    gets a fresh process instead, exactly like 304 always has — that fully
    resets whatever OpenGL/Qt state a previous viewer left behind.

    Blocks until the window is closed — that block IS the gate, same as
    before, just enforced by waiting on a subprocess instead of a call.
    """
    global _previewed_once

    if not SHOW_PREVIEW:
        return True
    if PREVIEW_ONLY_FIRST and _previewed_once:
        return True

    script = config.REPO_ROOT / "show_viewer.py"
    if not script.exists():
        print("  [preview] show_viewer.py not found at {} — cannot open "
              "the viewer".format(script), flush=True)
        describe_toolpath_fallback(toolpath, label)
        return True

    # Write just this toolpath to a scratch file for the subprocess to
    # read. Not the same file process() writes to data/processed — that one
    # holds the base path; this one holds whatever is about to run right
    # now, lane or standoff applied.
    scratch_dir = config.REPO_ROOT / "data" / "_preview_scratch"
    scratch_dir.mkdir(parents=True, exist_ok=True)
    scratch_file = scratch_dir / "current.json"

    from compas.data import json_dump
    context_frames = []
    for earlier in (context or []):
        context_frames.extend(earlier.frames)
    json_dump(
        {
            "frames": toolpath.frames,
            "context_frames": context_frames,
            "tile_id": toolpath.tile_id,
        },
        scratch_file,
    )

    print(flush=True)
    print("  ◆  opening the viewer for {} — close its window to continue".format(
        label or "this toolpath"), flush=True)

    try:
        result = subprocess.run(
            [sys.executable, str(script), str(scratch_file), label or "toolpath"],
            cwd=str(config.REPO_ROOT),
        )
        if result.returncode != 0:
            print("  [preview] viewer subprocess exited with an error "
                  "(code {})".format(result.returncode), flush=True)
            describe_toolpath_fallback(toolpath, label)
    except Exception as error:
        print(flush=True)
        print("  ╔" + "═" * 56 + "╗", flush=True)
        print("  ║  VIEWER DID NOT OPEN: {}{}║".format(
            str(error)[:33], " " * max(0, 33 - len(str(error)))), flush=True)
        print("  ╚" + "═" * 56 + "╝", flush=True)
        describe_toolpath_fallback(toolpath, label)
        print(flush=True)

    _previewed_once = True
    return True

def describe_toolpath_fallback(toolpath, label=""):
    """Printed whenever the viewer cannot be shown, so a path never just
    disappears silently. Not a substitute for looking at it, but enough to
    confirm it exists and roughly what it is.

    (Re-added — an earlier edit that rewrote preview() for the subprocess
    viewer accidentally deleted this along with it, since both were sitting
    in the same block of the file at the time.)
    """
    print("  no viewer — path summary for {}:".format(label or "this toolpath"),
          flush=True)
    print("    tile:    {}".format(toolpath.tile_id), flush=True)
    print("    frames:  {}".format(len(toolpath)), flush=True)
    print("    length:  {:.0f} mm".format(toolpath.length), flush=True)
    print("    first:   {}".format(toolpath.first.point), flush=True)
    print("    last:    {}".format(toolpath.last.point), flush=True)


def confirm(label=""):
    """Wait for Enter before moving. Returns False if the person declines."""
    if not CONFIRM_BEFORE_RUN:
        return True

    print(flush=True)
    print("  ┌" + "─" * 46 + "┐", flush=True)
    print("  │  ▶  YOUR TURN — {}".format((label or "this toolpath").ljust(28)) + "│", flush=True)
    print("  │     Enter = run it     s = skip it{}│".format(" " * 10), flush=True)
    print("  └" + "─" * 46 + "┘", flush=True)

    answer = input("  > ")
    if answer.strip().lower().startswith("s"):
        print("  skipped.", flush=True)
        return False
    return True


def gate(toolpath, label="", is_rotation=False, context=None):
    """Both checks, in order: look at it, then agree to it.

    In preview mode nothing moves, so closing the window and pressing Enter
    simply lets the loop carry on as though the robot had run.

    context: earlier Toolpaths to show alongside this one — see preview().

    Returns True if the robot should go ahead.
    """
    if is_rotation and not GATE_ROTATION:
        return True

    preview(toolpath, label=label, context=context)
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

    print("--- base toolpath ---")
    base = toolpath_from_projected(path_data={"strokes": strokes},
                                   tile_id="tile_001")
    print("{} frames, {:.0f} mm".format(len(base), base.length))

    print("\n--- what main.py does with it ---")
    lanes = base.lanes()
    print("{} lanes available (layer 1 uses lane 0, unshifted)".format(len(lanes)))
    water = base.with_standoff()
    print("watering standoff: {:.0f} mm from centre".format(
        water.first.point.distance_to_point(base.first.point) and
        water.first.point.length))

    print("\npipeline ok")
