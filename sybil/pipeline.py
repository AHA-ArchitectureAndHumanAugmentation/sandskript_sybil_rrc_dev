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

# --- Preview gate --------------------------------------------------------

SHOW_PREVIEW = False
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

PREVIEW_ONLY_FIRST = True
# When SHOW_PREVIEW is on, only show the viewer for the FIRST toolpath of a
# run rather than all 64. Lets you check the geometry is sane, then let the
# rest go through.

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


def _run(script, argument):
    """Run one pipeline script and wait for it."""
    path = config.REPO_ROOT / script
    if not path.exists():
        raise PipelineError("Pipeline script not found: {}".format(path))

    result = subprocess.run(
        [sys.executable, str(path), str(argument)],
        cwd=str(config.REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=PIPELINE_TIMEOUT_S,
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
    """Take raw drawn points all the way to a processed toolpath.

    Runs 301 then 302, exactly as running them by hand would, and returns
    the path of the processed file.

    Nothing is reimplemented here. If the projection or the tweening needs
    changing, it changes in 302 and the exhibition picks it up.
    """
    started = time.time() - 1.0     # a second of slack for clock rounding

    capture = save_capture(points, tile_id=tile_id)
    print("  [pipeline] captured {} point(s) -> {}".format(
        len(points), capture.parent.name), flush=True)

    _run(CONVERT_SCRIPT, capture)
    print("  [pipeline] 301 converted to compas", flush=True)

    _run(PROCESS_SCRIPT, capture)
    print("  [pipeline] 302 processed", flush=True)

    processed = newest_processed(after=started)
    if processed is None:
        raise PipelineError(
            "302 produced no new file in {}".format(config.PROCESSED_DIR))

    return processed


def toolpath_from_drawing(points, tile_id=None):
    """Raw drawn points in, a ready Toolpath out."""
    from sybil.toolpath import Toolpath

    processed = process_drawing(points, tile_id=tile_id)
    toolpath = Toolpath.from_json(processed)
    print("  [pipeline] {} frame(s), {:.0f} mm".format(
        len(toolpath), toolpath.length), flush=True)
    return toolpath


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

    answer = input("\n  Run {}? [Enter to run, 's' to skip] ".format(
        label or "this toolpath"))
    if answer.strip().lower().startswith("s"):
        print("  skipped.", flush=True)
        return False
    return True


def gate(toolpath, label=""):
    """Both checks, in order: look at it, then agree to it.

    Returns True if the robot should go ahead.
    """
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
