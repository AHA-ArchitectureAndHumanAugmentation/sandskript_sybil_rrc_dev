"""
Sybil — step 1: raw strokes to COMPAS frames.

WHAT THIS FILE IS FOR
This is 301, run in-process instead of as a subprocess with a JSON file on
either side.

    raw strokes (from tracking, in mm) -> a flat list of COMPAS Frames

Nothing here knows about the robot's reach, tweening, or lanes. It only
turns tracking's stroke format into geometry. That is what 301 did, and
that is all this does. process.py picks up from here.

301_convert_to_compas_json.py still exists as a standalone script for
converting a file by hand. Nothing here calls it, and it does not call
this — they are two independent ways of doing the same conversion.

Lives in the RRC repo only:
    sandskript_sybil_rrc_dev/sybil/convert.py
"""

from __future__ import annotations

from compas.geometry import Frame


class PathFormatError(ValueError):
    pass


def convert(strokes):
    """Raw strokes -> a flat list of COMPAS Frames.

    strokes is the format tracking sends: a list of strokes, each a list of
    points, each point holding a plane with origin/xaxis/yaxis in mm. This
    is exactly what 301's extract_strokes read, minus the dtype/guid JSON
    wrapper — there is no file in between any more, so there is nothing to
    wrap.
    """
    frames = []
    for stroke_index, stroke in enumerate(strokes):
        if not isinstance(stroke, list):
            raise PathFormatError("Stroke {} is not a list.".format(stroke_index))

        for point_index, item in enumerate(stroke):
            try:
                plane = item["plane"]
                origin = plane["origin"]
                xaxis = plane["xaxis"]
                yaxis = plane["yaxis"]
            except (KeyError, TypeError) as error:
                raise PathFormatError(
                    "Missing plane information at stroke {}, point {}.".format(
                        stroke_index, point_index)
                ) from error

            frames.append(Frame(origin, xaxis, yaxis))

    if not frames:
        raise PathFormatError("No frames came out of the strokes.")

    return frames


# --------------------------------------------------------------------------
# Check: python -m sybil.convert
# --------------------------------------------------------------------------

if __name__ == "__main__":
    strokes = [[
        {"plane": {"origin": [500 + i * 10, 900, 700 + i * 5],
                   "xaxis": [1, 0, 0], "yaxis": [0, 1, 0]}}
        for i in range(20)
    ]]

    frames = convert(strokes)
    print("{} frames".format(len(frames)))
    assert len(frames) == 20
    print("first point:", frames[0].point)

    print("\nconvert ok")
