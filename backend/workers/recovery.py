"""One recovery history per registered worker type, independent of process identity."""

import math
from collections import deque


class Recovery:
    WINDOW = 60

    def __init__(self):
        self.losses: deque[float] = deque()
        self.retry_at = 0.0
        self.reason = ""

    def lost(self, now: float, *, startup: bool = False):
        if self.retry_at:
            # Only a single readiness probe is allowed after a cooldown.
            self.reason = "Recovery attempt failed"
            self.retry_at = now + self.WINDOW
            return

        while self.losses and self.losses[0] <= now - self.WINDOW:
            self.losses.popleft()
        self.losses.append(now)
        self.reason = "Replacement failed" if startup else "Worker lost"
        if len(self.losses) >= 4:
            self.reason = "Four worker losses within 60 seconds"
            self.retry_at = now + self.WINDOW

    def remaining(self, now: float) -> int:
        return max(0, math.ceil(self.retry_at - now))

    def ready(self):
        # Normal replacements must not erase losses from the rolling window.
        if self.retry_at:
            self.losses.clear()
            self.retry_at = 0.0
        self.reason = ""
