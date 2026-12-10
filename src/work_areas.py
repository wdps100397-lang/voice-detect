"""Stabilize live bearings into work areas."""
from math import isfinite


class WorkAreaTracker:
    def __init__(self, update_seconds, *, left_right=False):
        self.max_gap = max(1.5, 2 * update_seconds)
        self.left_right = left_right
        self.timestamp = None
        self.clear()

    def clear(self):
        self.location = ""
        self.last_valid = None
        self.missing = False
        self.pending = None

    def update(self, direction, timestamp):
        if self.timestamp is not None:
            if timestamp <= self.timestamp:
                return self.location
            if timestamp - self.timestamp > self.max_gap:
                self.clear()
        self.timestamp = timestamp

        status, angle = direction["status"], direction.get("azimuth_deg")
        if status in ("disabled", "error"):
            self.clear()
        elif status != "ok" or angle is None or not isfinite(angle):
            self.pending = None
            if self.last_valid is not None and timestamp - self.last_valid >= 1.0:
                self.clear()
            self.missing = True
        else:
            if self.missing and self.last_valid is not None and timestamp - self.last_valid >= 1.0:
                self.clear()
            self.missing = False
            self.last_valid = timestamp
            target = self.candidate(angle)
            if target == self.location:
                self.pending = None
            elif self.pending is None or self.pending[0] != target:
                self.pending = target, timestamp
            elif timestamp - self.pending[1] >= 1.0:
                self.location = target
                self.pending = None
        return self.location

    def candidate(self, angle):
        if self.left_right:
            angle = (angle + 180) % 360 - 180
            edge = min(abs(angle), 180 - abs(angle))
            if edge == 0 or (self.location and edge <= 8):
                return self.location
            return "B" if angle > 0 else "A"
        # Eight degrees of hysteresis around the front/side and side/rear boundaries.
        if self.location == "B" and abs(angle) <= 53:
            return "B"
        if self.location == "A" and 37 <= angle <= 143:
            return "A"
        if self.location == "C" and -143 <= angle <= -37:
            return "C"
        if abs(angle) <= 45:
            return "B"
        if 45 < angle <= 135:
            return "A"
        if -135 <= angle < -45:
            return "C"
        return ""
