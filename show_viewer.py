#!/usr/bin/env python3
"""
show_viewer.py — opens ONE viewer window, then exits.

WHY THIS EXISTS
compas_viewer opening a second window inside the same already-running
Python process is unreliable — the first Viewer() works, a second one in
the same process can hang silently with no window and no error, because of
leftover OpenGL/Qt state left behind by the first.

304 never hits this because it only ever opens one viewer and exits. The
exhibition needs many, one after another, in one long-running process — so
each one is launched here instead, in its own short-lived subprocess. Fresh
process, fresh OpenGL state, every time. Exits the moment the window is
closed, same as closing it in-process always did.

Usage:
    python show_viewer.py <path_to_toolpath.json> <label>

Reads the same {"frames": [...], "tile_id": ...} shape process() always
writes. Not meant to be run by hand — sybil/pipeline.py launches this.
"""

import sys
from pathlib import Path

from compas.data import json_load

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fixed_geometry import SPHERE_CENTER, SAFETY_RADIUS
from robot_kinematics import forward_kinematics
from view_utils import show_comparison

from sybil import config
from sybil.toolpath import Toolpath


def main():
    if len(sys.argv) < 2:
        print("Usage: python show_viewer.py <toolpath.json> [label]")
        sys.exit(1)

    toolpath_path = Path(sys.argv[1])
    label = sys.argv[2] if len(sys.argv) > 2 else "toolpath"

    toolpath = Toolpath.from_json(toolpath_path)
    padded = toolpath.with_approach_and_retract()

    home_frame = None
    try:
        home_frame = forward_kinematics(config.HOME_URDF_PATH, config.HOME_CONFIG)
    except Exception as error:
        print("Could not compute the home frame: {}".format(error))

    print("Showing {} — {} frames. Close the window to continue.".format(
        label, len(padded)))

    show_comparison(
        padded.frames, padded.frames,
        sphere_center=SPHERE_CENTER, safety_radius=SAFETY_RADIUS,
        home_frame=home_frame,
    )


if __name__ == "__main__":
    main()
