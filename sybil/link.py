"""
Sybil — the link between the two programs.

WHAT THIS FILE IS FOR
The RRC side of the conversation with the tracking program. It opens the
sockets, sends, and receives. It does not decide anything, and it does not
touch geometry.

THE FLOW, as agreed:

    PATH_READY      tracking -> rrc    a path was tracked and saved
    TILE_ASSIGNED   rrc -> tracking    tile_id, material, job_id, source
                                       tracking then projects the drawn path
                                       onto that tile and writes the json
    JOB             tracking -> rrc    the PROJECTED path
                                       rrc runs it through 301 and 302
    DONE            rrc -> tracking    job_id, tile_id, layer, duration, aborts
    STATE           rrc -> tracking    IDLE | EXECUTING | HOLDING | FAULT

A JOB always arrives already projected onto its tile. This file does NOT
project anything. If a JOB arrives without geometry it is refused loudly,
rather than quietly substituting something plausible that was never put on
a tile.

SOCKETS
Two, one each way, so neither side can block the other:

    IN    PULL, bound here      tracking connects and pushes
    OUT   PUSH, connects out    tracking binds and pulls

Nothing here waits forever. Every receive has a timeout, so a silent
tracking program leaves the robot idle rather than frozen.

Lives in the RRC repo only:
    sandskript_sybil_rrc_dev/sybil/link.py
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import zmq


# ==========================================================================
# SETTINGS
# ==========================================================================

IN_ADDRESS = "tcp://0.0.0.0:5557"
# Where this program listens for the tracking program.
# 0.0.0.0 accepts connections from any machine on the network.
# Use 127.0.0.1 to accept only from this same machine.

OUT_ADDRESS = "tcp://127.0.0.1:5558"
# Where the tracking program is listening.
# On two machines, change 127.0.0.1 to the tracking PC's IP address.

RECEIVE_TIMEOUT_MS = 200
# How long to wait for a message before giving up and carrying on.
# Short, because the day loop has other things to do — watering, layers —
# and must not sit blocked waiting for a visitor who may never come.

JOB_TIMEOUT_S = 30.0
# After assigning a tile, how long to wait for the projected path to come
# back. Tracking has real work to do in that time: projecting onto the tile
# and writing the json. Generous on purpose.
# If it runs out, that drawing is abandoned and the robot carries on.

STATE_HEARTBEAT_S = 2.0
# How often to repeat the current state even when nothing has changed.
# Tracking uses this to decide whether a visitor may draw, so one dropped
# message must not leave capture stuck off.

SEND_HIGH_WATER = 100
# How many unsent messages to hold before dropping the oldest.
# Stops a disconnected tracking program from filling memory over a day.

VERBOSE = True
# True = print every message sent and received. Useful while wiring the two
# sides together. Set False for the exhibition.

# ==========================================================================


# Message names as constants, so a typo is an error rather than a message
# nobody ever answers.
PATH_READY = "PATH_READY"
TILE_ASSIGNED = "TILE_ASSIGNED"
JOB = "JOB"
DONE = "DONE"
STATE = "STATE"


class LinkError(RuntimeError):
    pass


def _log(direction, name, detail=""):
    if VERBOSE:
        print("  [link] {} {:<14} {}".format(direction, name, detail), flush=True)


class Link:
    """The RRC end of the conversation.

        with Link() as link:
            link.state("idle")
            ready = link.poll_path_ready()
    """

    def __init__(self, in_address=None, out_address=None):
        self.in_address = in_address or IN_ADDRESS
        self.out_address = out_address or OUT_ADDRESS
        self.context = None
        self.incoming = None
        self.outgoing = None
        self._last_state = None
        self._last_state_at = 0.0

    def __enter__(self):
        self.context = zmq.Context()

        self.incoming = self.context.socket(zmq.PULL)
        self.incoming.setsockopt(zmq.RCVTIMEO, RECEIVE_TIMEOUT_MS)
        self.incoming.bind(self.in_address)

        self.outgoing = self.context.socket(zmq.PUSH)
        self.outgoing.setsockopt(zmq.SNDHWM, SEND_HIGH_WATER)
        self.outgoing.setsockopt(zmq.LINGER, 0)
        self.outgoing.connect(self.out_address)

        print("\nLink open")
        print("  listening on {}".format(self.in_address))
        print("  sending to   {}".format(self.out_address))
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        for socket in (self.incoming, self.outgoing):
            if socket is not None:
                socket.close()
        if self.context is not None:
            self.context.term()
        print("\nLink closed.")
        return False

    # -- sending ----------------------------------------------------------

    def send(self, kind, **fields):
        """Send one message. Never blocks — if tracking is not listening the
        message is dropped rather than stalling the robot."""
        payload = dict(fields)
        payload["type"] = kind
        payload["sent_at"] = time.time()
        try:
            self.outgoing.send_string(json.dumps(payload), zmq.NOBLOCK)
            _log("->", kind, fields.get("tile_id") or fields.get("state") or "")
            return True
        except zmq.Again:
            _log("->", kind, "DROPPED — nobody listening")
            return False

    def tile_assigned(self, job_id, tile_id, material, source="drawn"):
        """Tell tracking which tile to project this drawing onto."""
        return self.send(TILE_ASSIGNED, job_id=job_id, tile_id=tile_id,
                         material=material, source=source)

    def done(self, job_id, tile_id, layer=None, duration_s=None,
             aborted=False, reason=None):
        """Report a finished layer, or a failed one with the reason.

        Always sent, including on abort. A silent failure leaves tracking
        waiting forever for a completion that never comes.
        """
        return self.send(DONE, job_id=job_id, tile_id=tile_id, layer=layer,
                         duration_s=duration_s, aborted=aborted, reason=reason)

    def state(self, state, force=False, **extra):
        """Tell tracking what the robot is doing.

        Repeated on a heartbeat as well as on change, so a dropped message
        cannot leave a visitor unable to draw.
        """
        now = time.time()
        changed = state != self._last_state
        due = (now - self._last_state_at) >= STATE_HEARTBEAT_S

        if not (changed or due or force):
            return False

        self._last_state = state
        self._last_state_at = now
        return self.send(STATE, state=state, **extra)

    # -- receiving --------------------------------------------------------

    def receive(self):
        """One message, or None if nothing arrived within the timeout."""
        try:
            raw = self.incoming.recv_string()
        except zmq.Again:
            return None

        try:
            message = json.loads(raw)
        except ValueError:
            print("  [link] ignoring a message that is not JSON", flush=True)
            return None

        _log("<-", message.get("type", "?"), message.get("job_id", ""))
        return message

    def poll_path_ready(self):
        """Has anyone drawn? Returns the message, or None.

        Anything else is discarded — a JOB with no matching TILE_ASSIGNED is
        stale by definition.
        """
        message = self.receive()
        if message is None:
            return None
        if message.get("type") != PATH_READY:
            return None
        return message

    def wait_for_job(self, job_id, timeout_s=None):
        """After assigning a tile, wait for the projected path to come back.

        Returns the JOB message, or None if it never arrives. Messages for a
        different job are ignored rather than confused with this one.
        """
        timeout_s = JOB_TIMEOUT_S if timeout_s is None else timeout_s
        deadline = time.time() + timeout_s

        while time.time() < deadline:
            message = self.receive()
            if message is None:
                continue
            if message.get("type") != JOB:
                continue
            if message.get("job_id") != job_id:
                _log("<-", JOB, "ignored — for a different job")
                continue
            return message

        _log("<-", JOB, "TIMED OUT after {:.0f} s".format(timeout_s))
        return None

    def drain(self):
        """Throw away anything waiting. Called when a window closes, so
        drawings from the last window do not spill into the next."""
        dropped = 0
        while self.receive() is not None:
            dropped += 1
        if dropped:
            print("  [link] dropped {} stale message(s)".format(dropped), flush=True)
        return dropped


# --------------------------------------------------------------------------
# Reading a JOB
# --------------------------------------------------------------------------

def geometry_from_job(message):
    """Where this job's projected path is.

    Tracking projects the drawing onto the assigned tile and writes a json.
    The JOB says where it is. That file is what goes into 301.

    A JOB carries one of:
        path        the json CONTENT itself               <- preferred
        path_file   a path to a json on disk
        points      bare projected points

    Content is preferred because a file path only means something on the
    machine that wrote it — the two programs may be on different PCs.

    Returns (path_data, path_file, points). Exactly one is set.

    This does NOT project anything. A JOB arrives already projected onto its
    tile, so missing geometry is a tracking failure and has to be visible —
    not smoothed over with a substitute that was never put on a tile.
    """
    path_data = message.get("path")
    path_file = message.get("path_file")
    points = message.get("points")

    if path_data:
        return path_data, None, None

    if path_file:
        resolved = Path(path_file)
        if not resolved.exists():
            raise LinkError(
                "JOB {} points at {}, which does not exist. If tracking runs "
                "on another machine, send the json content instead of a "
                "path.".format(message.get("job_id"), resolved)
            )
        return None, resolved, None

    if points:
        return None, None, points

    raise LinkError(
        "JOB {} carries no geometry. Tracking projects the drawing onto the "
        "tile before sending, so an empty JOB means that step "
        "failed.".format(message.get("job_id"))
    )


# --------------------------------------------------------------------------
# Check: python -m sybil.link
#
# Plays the robot half of the conversation so the tracking side can be
# tested against it. No robot, no geometry.
# --------------------------------------------------------------------------

if __name__ == "__main__":
    print("Playing the robot side. Run the tracking sender against it.")
    print("Ctrl+C to stop.\n")

    with Link() as link:
        try:
            while True:
                link.state("idle")

                ready = link.poll_path_ready()
                if ready is None:
                    continue

                job_id = ready.get("job_id") or "test-001"
                print("\n  a drawing arrived — assigning tile_001")
                link.tile_assigned(job_id, "tile_001", "substrate")
                link.state("awaiting_job", force=True)

                job = link.wait_for_job(job_id)
                if job is None:
                    print("  the projected path never came back")
                    continue

                try:
                    path_file, points = geometry_from_job(job)
                except LinkError as error:
                    print("  REFUSED: {}".format(error))
                    link.done(job_id, "tile_001", aborted=True, reason=str(error))
                    continue

                if path_file:
                    print("  projected path at {}".format(path_file))
                else:
                    print("  {} projected point(s) sent inline".format(len(points)))

                link.state("executing", force=True)
                time.sleep(1.0)
                link.done(job_id, "tile_001", layer=1, duration_s=1.0)
                print("  done\n")

        except KeyboardInterrupt:
            print("\nStopped.")
