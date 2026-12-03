import fcntl
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import monitor


class HealthcheckTests(unittest.TestCase):
    def test_monitor_marks_ready_before_the_first_balance_check(self):
        with TemporaryDirectory() as state_dir:
            state_file = Path(state_dir) / "last-alert"
            ready_file = Path(state_dir) / "ready"

            def stop_at_first_balance_check(_token):
                self.assertTrue(ready_file.is_file())
                raise KeyboardInterrupt

            with (
                patch.dict(os.environ, {"BALANCE_READY_FILE": str(ready_file)}, clear=True),
                patch.object(monitor, "STATE_FILE", state_file),
                patch.object(monitor, "fetch_balance", side_effect=stop_at_first_balance_check),
                self.assertRaises(KeyboardInterrupt),
            ):
                monitor.monitor("test-token", None)

    def test_monitor_stays_unready_when_the_state_volume_is_locked(self):
        with TemporaryDirectory() as state_dir:
            state_file = Path(state_dir) / "last-alert"
            ready_file = Path(state_dir) / "ready"

            with state_file.with_suffix(".lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                with (
                    patch.dict(os.environ, {"BALANCE_READY_FILE": str(ready_file)}, clear=True),
                    patch.object(monitor, "STATE_FILE", state_file),
                    self.assertRaises(monitor.MonitorError),
                ):
                    monitor.monitor("test-token", None)

            self.assertFalse(ready_file.exists())
