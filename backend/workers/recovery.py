"""One recovery history per registered worker type, independent of process identity."""

import math
from collections import deque


class Recovery:
    """Track rolling losses and cooldown for one worker type across process replacements."""

    WINDOW = 60

    def __init__(self):
        """Begin with no losses and no pending recovery deadline."""
        self.losses: deque[float] = deque()
        self.retry_at = 0.0
        self.reason = ""

    def lost(self, now: float, *, startup: bool = False):
        """Charge a loss at a monotonic timestamp. A failed probe restarts the cooldown."""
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
        """Round the remaining cooldown up to whole seconds for status reporting."""
        return max(0, math.ceil(self.retry_at - now))

    def ready(self):
        """Clear a successful probe while preserving ordinary rolling-window losses."""
        # Normal replacements must not erase losses from the rolling window.
        if self.retry_at:
            self.losses.clear()
            self.retry_at = 0.0
        self.reason = ""
