"""Process-local bookkeeping for long-poll water-level waits.

The API entry process is the only place requests are accepted, so a module
level registry gives the status board (and the drill) an observable view of
how many waits are in flight and how they ended. It is intentionally only a
counter: the wait loop itself stays driven by the durable water lines.
"""

import threading
from time import monotonic

# Polling cadence for the pinned lane's durable water line. Five milliseconds
# keeps catch-up detection well inside a 250 ms budget while a few dozen
# overlapping waiters stay cheap for the singleton cursor reads.
POLL_INTERVAL_MS = 5


class WaitRegistry:
    def __init__(self):
        self._lock = threading.Lock()
        self.active = 0
        self.started = 0
        self.fulfilled = 0
        self.timed_out = 0
        self.canceled = 0
        self._detail = {}

    def begin(self, lane, required, wait_ms):
        with self._lock:
            self.started += 1
            wid = self.started
            self.active += 1
            self._detail[wid] = dict(id=wid, lane=lane, required=required,
                                    wait_ms=wait_ms, since=monotonic())
            return wid

    def end(self, wid, outcome):
        with self._lock:
            self.active = max(0, self.active - 1)
            self._detail.pop(wid, None)
            if outcome == 'fulfilled':
                self.fulfilled += 1
            elif outcome == 'timed_out':
                self.timed_out += 1
            elif outcome == 'canceled':
                self.canceled += 1

    def snapshot(self):
        with self._lock:
            now = monotonic()
            return dict(active=self.active, started=self.started,
                         fulfilled=self.fulfilled, timed_out=self.timed_out,
                         canceled=self.canceled,
                         active_detail=[dict(id=item['id'], lane=item['lane'],
                                             required=item['required'],
                                             wait_ms=item['wait_ms'],
                                             age_ms=round((now - item['since']) * 1000, 1))
                                         for item in self._detail.values()])


registry = WaitRegistry()
