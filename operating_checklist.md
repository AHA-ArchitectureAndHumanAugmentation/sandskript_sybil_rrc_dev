# Sybil — Operating Checklist

Six ways to run the system, each with the exact settings for both `main.py`
files. Nothing assumed — every table lists every setting that matters for
that scenario.

Two repos, two terminals, two copies of `main.py`:

- **RRC** — `sandskript_sybil_rrc_dev/main.py` — the robot side
- **Tracking** — `sandskript_sybil_tracking_projecting_dev/main.py` — the
  camera/drawing side

---

## Before any real-robot run

Applies to scenarios 1, 2, 3, and 4 — anywhere `MODE = "execute"` appears.

- [ ] Emergency stop physically reachable
- [ ] Workspace clear — no hands, no hose snagging
- [ ] Air pressure on, checked separately from the robot
- [ ] Speed reduced for the first run of any new geometry
- [ ] `SPRAY = False` for the very first pass on unfamiliar geometry — motion
      only, confirms reach and timing before material touches anything
- [ ] `data/jobs/<today>/` cleared of leftover test data if it would confuse
      tile selection or the day's job count

---

## 1. Full autopilot — real exhibition

Real robot, real timer, real camera, unattended.

**RRC `main.py`**

```python
DEBUG_MODE = False
MODE       = "execute"
RUN_ONLY   = "day"
START_AT   = None              # uses the real clock

TILE_SELECT_MODE = "auto"      # or "start_then_auto" for the very first day
```

**Tracking `main.py`**

```python
EMULATE_CAPTURE   = False           # real camera
IDLE_DRAW_AFTER_S = <real value>    # falls back to the repertoire if
                                    # nobody draws for this long
```

**Also confirm**

- [ ] Watering paths exist for every A and B tile
      (`data/tile_paths/A/`, `data/tile_paths/B/`)
- [ ] `python -m sybil.tiles` shows no `MISSING` paths
- [ ] Started early enough that the program is running before the first
      scheduled watering window — it will sit and wait for the clock

---

## 2. Debug interaction — robot moving, no camera

Real arm, watching every step, drawings triggered by hand instead of a
camera.

**RRC `main.py`**

```python
DEBUG_MODE = True
MODE       = "execute"          # the arm WILL move
RUN_ONLY   = "interaction"

TILE_SELECT_MODE = "fixed"      # know which tile you're standing at
FIXED_TILE_ID    = "tile_001"
```

**Tracking `main.py`**

```python
EMULATE_CAPTURE   = True
IDLE_DRAW_AFTER_S = 999999.0    # Enter only — nothing draws on its own
```

**How it goes:** press Enter in tracking → watch RRC step through drawing
received → tile selected → projected → converted → tweened → viewer opens
→ press Enter in RRC to actually move → `DONE` → `READY` again. No
real-time window limit while testing this way, so no rush between steps.

---

## 3. Debug the watering rotation — robot moving, no camera needed

The rotation never talks to tracking — this scenario doesn't need the
second terminal at all.

**RRC `main.py`**

```python
DEBUG_MODE = True
MODE       = "execute"
RUN_ONLY   = "rotation"
```

Every tile gets its own viewer and its own Enter press, one after another,
using whatever is in `data/tile_paths/A/` and `data/tile_paths/B/`.

---

## 4. Debug maintenance — robot moving, no camera needed

Maintenance only reads what is already saved in `data/jobs/` — it also
never talks to tracking. Run scenario 2 first (even in preview) so there is
something on disk to maintain.

**RRC `main.py`**

```python
DEBUG_MODE = True
MODE       = "execute"
RUN_ONLY   = "maintenance"
```

If `data/jobs/<today>/` is empty, it says so plainly and stops — nothing
to do yet.

---

## 5. Debug — no robot, no camera

Pure logic and geometry. Safe to run anywhere, any time — nothing physical
happens.

**RRC `main.py`**

```python
DEBUG_MODE = True
MODE       = "preview"
RUN_ONLY   = "interaction"      # or "maintenance" / "rotation"
```

**Tracking `main.py`** — only needed if `RUN_ONLY = "interaction"`

```python
EMULATE_CAPTURE   = True
IDLE_DRAW_AFTER_S = 999999.0
```

Same viewer, same Enter-stepping as scenario 2 — `PreviewSession` prints
what it would do instead of moving.

---

## 6. Simulate a whole day, fast — no robot, no camera

Checks the schedule itself: windows opening and closing on time,
maintenance catching up on drawings, the backlog clearing by the last
window.

**RRC `main.py`**

```python
DEBUG_MODE   = False            # straight through, no waiting
MODE         = "preview"
RUN_ONLY     = "day"
FAST_FORWARD = 60               # a whole day in a few minutes
PREVIEW_MOTION_SPEED = 60
START_AT     = "09:00"
```

**Tracking `main.py`**

```python
EMULATE_CAPTURE   = True
IDLE_DRAW_AFTER_S = 5.0    # keeps producing drawings on its own — without
                          # this, interaction windows pass empty and this
                          # only proves the clock works, not the whole day
```

Let it run to `DAY COMPLETE`. Read the final summary — each window's job
count, finished vs. unfinished — and `data/timings.json` for the measured
cycle times the schedule is now tuning itself against.

---

## Quick reference

| Scenario | `DEBUG_MODE` | `MODE` | `RUN_ONLY` | Tracking needed |
|---|---|---|---|---|
| 1. Full autopilot | `False` | `execute` | `day` | yes, real camera |
| 2. Debug interaction | `True` | `execute` | `interaction` | yes, Enter-triggered |
| 3. Debug rotation | `True` | `execute` | `rotation` | no |
| 4. Debug maintenance | `True` | `execute` | `maintenance` | no |
| 5. Debug, no robot | `True` | `preview` | any | only for `interaction` |
| 6. Simulate a day | `False` | `preview` | `day` | yes, low idle timer |
