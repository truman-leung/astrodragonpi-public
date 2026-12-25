"""CPU temperature and throttled-flag decoding, and the warn-only heat/throttle alerts."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tests.pi import support


class DecodeTests(unittest.TestCase):
    def test_throttled_bits(self):
        decode = support.adp_app.decode_throttled
        self.assertEqual(decode(0), [])
        self.assertEqual(decode(0x1), ["under_voltage"])
        self.assertEqual(decode(0x3), ["under_voltage", "frequency_capped"])
        self.assertEqual(decode(0x50000), ["under_voltage_occurred", "throttled_occurred"])
        self.assertIn("bit_5", decode(0x20))


class ThermalAlertTests(unittest.TestCase):
    def test_heat_and_throttle_alerts_rearm(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            (tmp / "thermal").write_text("79000\n", encoding="utf-8")
            (tmp / "throttled").write_text("0x40000\n", encoding="utf-8")
            support.clock_marker(tmp / "field")
            server = support.Server(tmp)
            try:
                with server:
                    app = server.app
                    kinds = [alert["kind"] for alert in app.alerts.recent(50)]
                    self.assertIn("heat", kinds)
                    self.assertIn("throttle", kinds)
                    self.assertEqual(app.cpu.status()["temp_c"], 79.0)
                    self.assertEqual(app.cpu.status()["throttled_hex"], "0x40000")
                    heat_count = kinds.count("heat")
                    (tmp / "thermal").write_text("70000\n", encoding="utf-8")
                    app.cpu.sample(force=True)
                    app._status._check_heat()              # below the rearm point: no new alert
                    self.assertEqual([a["kind"] for a in app.alerts.recent(50)].count("heat"),
                                     heat_count)
                    (tmp / "thermal").write_text("79000\n", encoding="utf-8")
                    app.cpu.sample(force=True)
                    app._status._check_heat()
                    self.assertEqual([a["kind"] for a in app.alerts.recent(50)].count("heat"),
                                     heat_count + 1)
            finally:
                server.app.close()


if __name__ == "__main__":
    unittest.main()
