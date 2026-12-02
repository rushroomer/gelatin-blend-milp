"""Wall-clock deadline survives an unresponsive native solver."""
import subprocess
import sys
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from src.desktop_deadline import solve_desktop_order


class DesktopDeadlineTests(unittest.TestCase):
    def run_stalled(self, checkpoint):
        launch = subprocess.Popen
        process = None

        def stall(command, **options):
            nonlocal process
            script = "import sys,time,pickle,pathlib; from types import SimpleNamespace; "
            if checkpoint:
                script += "p=pathlib.Path(sys.argv[1]); (p/'verified').write_bytes(pickle.dumps(SimpleNamespace(solutions=['verified']))); "
            script += "time.sleep(120)"
            process = launch([sys.executable, "-c", script, command[-1]], **options)
            return process

        start = time.monotonic()
        try:
            with patch("src.desktop_deadline.subprocess.Popen", side_effect=stall):
                return solve_desktop_order([], {}, wall_seconds=1)
        finally:
            self.assertLess(time.monotonic()-start, 4)
            self.assertIsNotNone(process.poll())

    def test_no_recipe_on_timeout(self):
        with self.assertRaisesRegex(RuntimeError, "限时内未找到已核验"):
            self.run_stalled(False)

    def test_timeout_keeps_verified_recipe(self):
        report = self.run_stalled(True)
        self.assertEqual(report.solutions, ["verified"])
        self.assertEqual(report.search_completeness, "PARTIAL_TIME_LIMITED")
