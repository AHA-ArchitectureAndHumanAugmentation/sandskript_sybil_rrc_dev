# Sybil — RRC

The robot side of the Sybil installation for Ars Electronica 2026. Runs the
exhibition day: visitors draw, the robot sprays live, then layers and
waters in the maintenance windows between. Talks to the tracking repo over
ZeroMQ, receives a projected path, converts and tweens it, shows it in a
viewer, and runs it — for real or in preview, depending on one setting.

Built on Ruth's original `sandskript_compas_rrc` reference scripts.
Restructured since into the package below; the numbered scripts (`301`,
`302`, `304`) that used to be the whole pipeline are now either folded into
`sybil/` or kept as standalone tools.

> **Safety.** This controls a physical robot and a pneumatic sprayer.
> `MODE = "preview"` in `main.py` and `304_send_to_robot.py` is the only
> gate between this code and real motion — check it before running
> anything. Keep the emergency stop accessible. Verify tool, work object
> and workspace before a real run.

## Repository structure

```text
sandskript_sybil_rrc_dev/
├── main.py                    the exhibition — start this in the morning
├── 304_send_to_robot.py       run ONE processed path by hand, standalone
│
├── sybil/                     the package everything else imports
│   ├── config.py                robot calibration — HOME_CONFIG, speeds, tool, wobj
│   ├── messages.py               the message protocol — IDENTICAL to tracking's copy
│   ├── link.py                   ZMQ to the tracking program
│   ├── net.py                    the physical net mesh — distance, project, clearance
│   ├── convert.py                raw strokes -> COMPAS frames (was 301)
│   ├── process.py                tween into the robot's reach (was 302)
│   ├── pipeline.py               capture -> convert -> process -> lanes, and the debug gate
│   ├── toolpath.py               the Toolpath class — lanes, watering standoff, safe frames
│   ├── tiles.py                  discovers tiles from surfaces/, A and B classes
│   ├── jobs.py                   one day's drawings, persisted to data/jobs/
│   └── schedule.py               windows, caps, plan A/B, measured cycle times
│
├── show_viewer.py              opens ONE viewer window, then exits — see below
├── fixed_geometry.py            SPHERE_CENTER, SAFETY_RADIUS — shared by everything
├── robot_kinematics.py          offline forward kinematics, for the viewer's home marker
├── view_utils.py                the compas_viewer comparison window itself
│
├── 301_convert_to_compas_json.py   kept for testing a file by hand
├── 302_process_toolpath.py         kept for testing a file by hand
├── 301b_flat_path_to_tile.py       synthetic test path generator, no Rhino needed
│
├── legacy/                    retired scripts, kept for reference — see below
├── surfaces/                   tile_*.obj — one mesh per tile
├── sybil_geo/surface.obj       the whole net, one mesh
│
├── data/
│   ├── in/                     raw captures land here
│   ├── compas/                 convert()'s output
│   ├── processed/              process()'s output — what 304 reads
│   ├── jobs/<date>/             the day's drawings, one file per job, survives a restart
│   ├── tile_paths/
│   │   ├── A/                  each A tile's most recent drawing — overwritten every time
│   │   └── B/                  each B tile's Grasshopper path — authored once, never touched here
│   └── timings.json             measured cycle times, so the schedule tunes itself
│
├── env_compas_rrc.yml
└── docker/docker-compose.yml
```

### What moved where, from the original structure

| Used to be | Now |
|---|---|
| `301_convert_to_compas_json.py`, run as a subprocess | `sybil/convert.py`, called directly |
| `302_process_toolpath.py`, run as a subprocess | `sybil/process.py`, called directly |
| `pipeline_utils.py` | `sybil/pipeline.py` |
| `tile_selector.py`, `tile_announcer.py`, `tile_receiver.py`, `tile_status.py` | `sybil/tiles.py`, `sybil/link.py`, `sybil/jobs.py` |
| `300_watch_and_run.py`, `300b_*.py` | `main.py`, run against real ZMQ instead of file-watching |
| Duplicate robot code inside `304_send_to_robot.py` | `sybil/executor.py`, imported by both `main.py` and `304` |

`304` still runs exactly as it always has — same toggles, same staged
`TEST_STEP`, same preview-then-execute flow. It now imports its robot code
from `sybil/` instead of defining its own copy, so it can never drift from
what the exhibition uses.

## Workflow

**One visitor drawing:**

```text
tracking sends PATH_READY  (someone drew something)
        ↓
this side picks a tile, sends TILE_ASSIGNED
        ↓
tracking projects the drawing onto that tile, sends JOB back
        ↓
sybil/convert.py    — raw strokes -> COMPAS frames
        ↓
sybil/process.py    — tweened into the robot's reach, saved to data/processed/
        ↓
sybil/toolpath.py   — lanes (substrate) or standoff (water) applied
        ↓
the viewer opens — DEBUG_MODE only, otherwise skipped
        ↓
executed for real (MODE = "execute") or pretended (MODE = "preview")
        ↓
DONE sent back to tracking, job saved to data/jobs/
        ↓
back to READY
```

**One exhibition day**, from `main.py`:

```text
before 10:00     ROTATION      water every tile, its own saved path
10:00-10:30      INTERACTION   visitors draw, layer 1 sprays live
10:30-12:00      MAINTENANCE   drawn tiles get remaining layers, then watering;
                                every untouched tile — A or B — watered with its
                                own saved path instead
                 ... repeated four times ...
16:30-18:00      MAINTENANCE   plus anything deferred earlier
after 18:00      ROTATION      water every tile again
```

## Requirements

Same as the original setup — see `env_compas_rrc.yml`:

- Windows, Conda or Miniconda
- Docker Desktop (ROS, rosbridge, ABB driver)
- Rhino 8 + Grasshopper, for authoring B-tile paths and tile meshes
- ABB RobotWare configured for `compas_rrc`
- ABB GoFa, controller, FlexPendant, spraying tool, pneumatic valve

```bash
conda env create -f env_compas_rrc.yml
conda activate compas_rrc
pip install pyzmq --break-system-packages
python -c "import compas, compas_rrc, compas_fab, roslibpy, zmq; print('ok')"
```

## Running the exhibition

Open `main.py`. Everything you would change is in the `SETTINGS` block at
the top.

### The one safety gate

```python
DEBUG_MODE = True
# True  = viewer opens before EVERY toolpath, robot waits for Enter.
#         Sit there, look at each path, press Enter. This is how you test
#         with the real arm, and how you check the pipeline without one.
# False = unattended. No viewer, no waiting. What the exhibition uses.

MODE = "preview"
# "preview"  nothing connects to the robot, everything is printed and timed
# "execute"  connects to ROS and moves the real arm
```

### What to run

```python
RUN_ONLY = "day"
# "day"           the whole exhibition day
# "interaction"   one interaction window only — needs tracking running,
#                 no real-time limit while testing, stops on cap or Ctrl+C
# "maintenance"   one maintenance window, on whatever is already on disk
# "rotation"      water every tile once, using its own saved path
```

### Tile selection

```python
TILE_SELECT_MODE = "auto"
# "auto"             least substrate today gets picked first
# "fixed"            always FIXED_TILE_ID, every single time — for testing
# "start_then_auto"  START_TILE_ID for the FIRST drawing only, auto after
```

### Timing

```python
FAST_FORWARD = 1          # 1 = real time, required when tracking is running
PREVIEW_MOTION_SPEED = 60 # fake robot motions finish fast even at real clock speed
START_AT = "10:00"        # where in the day to begin
```

### Lane shifting

```python
LANES_ENABLED = True      # sybil/toolpath.py — False runs every layer on the
                           # unshifted original path, no net/reach correction
```

## The viewer

Each viewer opens in its **own short-lived subprocess** (`show_viewer.py`),
not inside the long-running `main.py` process. A second `compas_viewer`
window opened inside an already-running process can hang silently — no
window, no error. A fresh process per viewer avoids that entirely, at the
cost of a second or two per call.

If the viewer genuinely cannot open, the path is printed instead — tile,
frame count, length, first and last point — so nothing disappears
silently.

## Data formats

**Raw capture**, `data/in/<timestamp>/path.json` — a list of strokes, each
a list of points as planes, coordinates in millimetres:

```json
{
  "tile_id": "tile_012",
  "strokes": [[
    { "plane": { "origin": [200.0, 500.0, 0.0], "xaxis": [1,0,0], "yaxis": [0,-1,0] } }
  ]]
}
```

**Converted / processed frames**, `data/compas/` and `data/processed/` — a
flat list of COMPAS `Frame` objects, same shape either stage:

```json
{
  "frames": [
    { "dtype": "compas.geometry/Frame",
      "data": { "point": [200.0, 500.0, 0.0], "xaxis": [1,0,0], "yaxis": [0,-1,0] } }
  ],
  "tile_id": "tile_012"
}
```

**A tile's watering path**, `data/tile_paths/A/<tile_id>.json` — same
frames shape, overwritten every time a fresh drawing is sprayed on that
tile. **B tiles**, `data/tile_paths/B/<tile_id>.json` — same shape,
authored once in Grasshopper, never touched by runtime code.

## Safety checklist

- [ ] Correct tool mounted, correct ABB tool data selected
- [ ] Correct work object selected and calibrated
- [ ] Digital outputs confirmed — pump, spray valve
- [ ] Air pressure and valve operation checked separately
- [ ] `DEBUG_MODE` and `MODE` set deliberately, not left over from testing
- [ ] `304_send_to_robot.py`, `TEST_STEP` 0→4 completed before 5
- [ ] Robot speed reduced for the first run of a new path
- [ ] Workspace clear, hose cannot catch or enter the joints
- [ ] Emergency stop accessible
- [ ] Spray output confirmed OFF before approaching the robot

## Troubleshooting

**`messages.py` differs between the two repos.** Both copies must be
byte-identical — the protocol version guard will refuse a mismatched
message rather than silently mangling it. Copy one over the other.

**A second viewer window never appears, `main.py` seems stuck.** Fixed —
each viewer now runs in its own subprocess via `show_viewer.py`. If it
still happens, `show_viewer.py` may be missing from the repo root, or
`robot_kinematics.py` / `view_utils.py` / `fixed_geometry.py` aren't
importing cleanly — check with `python -c "import view_utils"` etc.

**Tracking says `TILE_ASSIGNED TIMED OUT`.** RRC was busy — mid-viewer, or
waiting at the confirm prompt from a previous drawing — when the message
arrived. In `DEBUG_MODE`, wait for the boxed `READY` banner before
triggering another drawing on the tracking side.

**A whole interaction window passes in a few real seconds.**
`FAST_FORWARD` is set high. It must be `1` when tracking is running, since
tracking's waits are in real seconds.

**Lane shifting looks wrong — path drifts toward the robot, or into the
net.** Set `LANES_ENABLED = False` in `sybil/toolpath.py` to run without
shifting while this is worked out. See `sybil/toolpath.py`'s own comments
for the two corrections involved (net clearance, reach sphere) and why a
single pass isn't always enough on a sharply curved tile.

**`git checkout` breaks "pick the newest file" logic.** `git checkout`
resets every file's modified-time. Anything that needs "the newest
capture" sorts by the timestamp in the *folder name*, not modified-time,
specifically to avoid this.

**An edit doesn't seem to take effect.** Confirm it saved:

```powershell
Get-Content the_file.py | Select-String "the thing you added"
```

## Current status

Working: the full day loop, real ZMQ round trip with tracking, real
convert/tween, per-subprocess viewer, job persistence across a restart,
schedule that tunes itself from measured cycle times, A/B tile watering
unified under one mechanism.

Open: lane shifting needs another pass (net-clearance correction under
sharp curvature, cumulative viewer context) — disabled via
`LANES_ENABLED = False` until then. Most A tiles have no watering path yet
— final tiling and pre-drawn toolpaths are still being generated.

## Project

**Sandskript — Sybil**
MAS Architecture and Digital Fabrication, ETH Zürich, 2026
