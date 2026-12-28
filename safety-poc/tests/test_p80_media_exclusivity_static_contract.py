#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]
SUPERVISOR = ROOT / "custom_components" / "comelit" / "supervisor.py"
BUTTON = ROOT / "custom_components" / "comelit" / "button.py"
INIT = ROOT / "custom_components" / "comelit" / "__init__.py"
SENSOR = ROOT / "custom_components" / "comelit" / "sensor.py"


class P80MediaExclusivityStaticContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.supervisor = SUPERVISOR.read_text(encoding="utf-8")
        cls.button = BUTTON.read_text(encoding="utf-8")
        cls.init = INIT.read_text(encoding="utf-8")
        cls.sensor = SENSOR.read_text(encoding="utf-8")







    def test_unified_supervisor_has_no_pause_or_media_door_dispatch(self) -> None:
        self.assertNotIn("async def async_pause_for_media", self.supervisor)
        self.assertNotIn("async def async_resume_after_media", self.supervisor)
        self.assertNotIn("media_transport.async_open_door(", self.supervisor)
        self.assertIn('"media_paused": False', self.supervisor)
        self.assertIn("self._runtime.async_open_door(", self.supervisor)
        self.assertIn("async with self._lifecycle_lock:", self.supervisor)
        self.assertIn("await supervisor.async_open_entrance_door(", self.init)
        self.assertIn("await self._supervisor.async_open_entrance_door(", self.button)
        self.assertIn("await self._supervisor.async_open_gate_door(", self.button)

    def test_listener_sensor_exposes_media_pause(self) -> None:
        self.assertIn('"media_paused": status["media_paused"]', self.sensor)


if __name__ == "__main__":
    unittest.main()
