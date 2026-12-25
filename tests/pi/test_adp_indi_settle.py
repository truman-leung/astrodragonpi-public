"""adp_indi.Camera.settle: the SV705C's Busy relapse after an abort mid-exposure (bench B6, 2026-11-08).

Measured on the Pi: CCD_ABORT_EXPOSURE 0.2 s into a 0.5 s exposure reads Idle at first, then the
driver flips CCD_EXPOSURE back to Busy on its own ~2-3 s later and stays there; a second abort holds.
"""
from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path

PI_DIR = Path(__file__).resolve().parents[2] / "pi"
if str(PI_DIR) not in sys.path:
    sys.path.insert(0, str(PI_DIR))

import adp_indi  # noqa: E402

DEVICE = "SVBONY CCD SV705C"


class RelapsingCamera:
    """CCD_EXPOSURE that relapses to Busy ``relapse_after`` s after the first abort, never after later ones."""

    def __init__(self, state="Busy", relapse_after=0.3):
        self._state = state
        self.relapse_after = relapse_after
        self.aborts = []
        self._relapse_at = None

    def state(self, device, name):
        if self._relapse_at is not None and time.monotonic() >= self._relapse_at:
            self._relapse_at = None
            self._state = "Busy"
        return self._state

    def prop(self, device, name):
        return {"kind": "Switch", "values": {"ABORT": "Off"}} if name == "CCD_ABORT_EXPOSURE" else None

    def new_vector(self, device, name, kind, values):
        if name == "CCD_ABORT_EXPOSURE":
            self.aborts.append(time.monotonic())
            self._state = "Idle"
            if len(self.aborts) == 1:
                self._relapse_at = time.monotonic() + self.relapse_after

    def wait_until(self, condition, timeout, what):
        deadline = time.monotonic() + timeout
        while not condition():
            if time.monotonic() >= deadline:
                raise adp_indi.IndiError(f"timed out waiting for {what}")
            time.sleep(0.02)

    def pump(self, timeout):
        time.sleep(min(timeout, 0.05))


class SettleTests(unittest.TestCase):
    def test_settle_re_aborts_a_relapse_to_busy(self):
        client = RelapsingCamera()
        camera = adp_indi.Camera(client, DEVICE)
        aborted = camera.abort()                       # Idle at once, Busy again 0.3 s later
        self.assertTrue(aborted)
        camera.settle(timeout=5.0, quiet=0.8, watch=aborted)
        self.assertEqual(len(client.aborts), 2)        # the relapse was caught and aborted again
        self.assertEqual(client.state(DEVICE, "CCD_EXPOSURE"), "Idle")

    def test_settle_without_an_abort_returns_at_once_when_idle(self):
        client = RelapsingCamera(state="Ok")
        camera = adp_indi.Camera(client, DEVICE)
        started = time.monotonic()
        camera.settle(timeout=5.0, quiet=2.0, watch=False)
        self.assertLess(time.monotonic() - started, 0.5)
        self.assertEqual(client.aborts, [])


if __name__ == "__main__":
    unittest.main()
