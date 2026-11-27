"""Cooperative pause for a group of archive workers controlled through stdin."""

import os
import threading
import time
from contextlib import contextmanager


class PauseControl:
    def __init__(self, emit):
        self.emit = emit
        self.condition = threading.Condition()
        self.active = 0
        self.requested = False
        self.cancelled = False
        self.paused_at = None
        self.held_seconds = 0.0

    def _acknowledge(self):
        if self.requested and self.active == 0 and self.paused_at is None:
            self.paused_at = time.monotonic()
            self.emit("control", "", "Paused", state="paused")

    def command(self, line):
        with self.condition:
            if line == "pause" and not self.requested and not self.cancelled:
                self.requested = True
                self.emit("control", "", "Pausing at a safe boundary", state="pausing")
                self._acknowledge()
            elif line == "resume" and self.requested:
                if self.paused_at is not None:
                    self.held_seconds += time.monotonic() - self.paused_at
                self.requested = False
                self.paused_at = None
                self.emit("control", "", "Resumed", state="running")
                self.condition.notify_all()

    def clock(self):
        with self.condition:
            now = time.monotonic() if self.paused_at is None else self.paused_at
            return now - self.held_seconds

    def cancel(self):
        with self.condition:
            self.cancelled = True
            self.requested = False
            self.condition.notify_all()

    def _wait(self):
        self.condition.wait_for(lambda: not self.requested or self.cancelled)
        if self.cancelled:
            raise InterruptedError("Download control closed. Partial transfers can be resumed.")

    @contextmanager
    def activity(self):
        """Register work only after acquiring any lock shared with other workers."""
        with self.condition:
            self._wait()
            self.active += 1
        try:
            yield
        finally:
            with self.condition:
                self.active -= 1
                self._acknowledge()

    def checkpoint(self, before_wait=None):
        """Park the current activity. Return whether its stream was released."""
        if not self.requested and not self.cancelled:
            return False
        # Keep this worker active while flushing/closing, so the acknowledgement
        # includes the last staged bytes and no open model download connections.
        released = before_wait is not None and self.requested
        if released:
            before_wait()
        with self.condition:
            self.active -= 1
            try:
                self._acknowledge()
                self._wait()
            finally:
                self.active += 1
        return released

    def listen(self, fd):
        # A raw duplicate avoids a daemon reader holding sys.stdin's buffered lock
        # during interpreter shutdown. Only the two fixed commands have meaning.
        pipe = os.fdopen(os.dup(fd), "rb", buffering=0)

        def read_commands():
            try:
                with pipe:
                    for line in pipe:
                        if line.strip() in (b"pause", b"resume"):
                            self.command(line.strip().decode("ascii"))
            finally:
                self.cancel()

        threading.Thread(target=read_commands, name="archive-control", daemon=True).start()
