import unittest

from linkbot.browser_health import BrowserHealthChecker
from linkbot.models import BrowserHealthStatus


def _fake_runner(outputs: dict[str, tuple[int, str]]):
    def run(cmd: list[str]) -> tuple[int, str]:
        key = " ".join(cmd)
        for prefix, result in outputs.items():
            if key.startswith(prefix):
                return result
        return 0, ""

    return run


class TestBrowserHealthChecker(unittest.TestCase):
    def test_ready_when_ram_healthy_engine_available_and_no_stale_processes(self) -> None:
        checker = BrowserHealthChecker(
            runner=_fake_runner(
                {
                    "vm_stat": (
                        0,
                        "Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
                        "Pages free:                               40000.\n"
                        "Pages inactive:                           30000.\n",
                    ),
                    "memory_pressure": (0, "System-wide memory free percentage: 55%\n"),
                    "openmausbot browser status": (
                        0,
                        "browser engine: agent-browser 0.39.0; browser: Google Chrome (installed; not started yet)\n",
                    ),
                    "ps -axo pid,command": (0, "  100 /sbin/launchd\n  200 /usr/bin/python3\n"),
                }
            )
        )
        res = checker.preflight(now_iso="2026-12-19T20:00:00Z")
        self.assertEqual(res.status, BrowserHealthStatus.READY)
        self.assertTrue(res.browser_engine_ready)
        self.assertEqual(res.memory_pressure, "normal")
        self.assertEqual(res.stale_browser_processes, 0)
        self.assertGreater(res.available_ram_mb or 0, 768)

    def test_degraded_when_warn_pressure_or_stale_process_detected(self) -> None:
        checker = BrowserHealthChecker(
            runner=_fake_runner(
                {
                    "vm_stat": (
                        0,
                        "Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
                        "Pages free:                               20000.\n"
                        "Pages inactive:                           15000.\n",
                    ),
                    "memory_pressure": (0, "System-wide memory free percentage: 22%\n"),
                    "openmausbot browser status": (
                        0,
                        "browser engine: agent-browser 0.39.0; browser: Google Chrome (installed)\n",
                    ),
                    "ps -axo pid,command": (
                        0,
                        "  100 /sbin/launchd\n  450 /opt/agent-browser --daemon\n",
                    ),
                }
            )
        )
        res = checker.preflight(now_iso="2026-12-19T20:00:00Z")
        self.assertEqual(res.status, BrowserHealthStatus.DEGRADED)
        self.assertEqual(res.memory_pressure, "warn")
        self.assertEqual(res.stale_browser_processes, 1)
        self.assertTrue(res.recommendations)

    def test_blocked_when_browser_engine_unavailable(self) -> None:
        checker = BrowserHealthChecker(
            runner=_fake_runner(
                {
                    "vm_stat": (
                        0,
                        "Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
                        "Pages free:                               40000.\n",
                    ),
                    "memory_pressure": (0, "System-wide memory free percentage: 50%\n"),
                    "openmausbot browser status": (
                        1,
                        "browser engine: unavailable (agent-browser is not installed)\n",
                    ),
                    "ps -axo pid,command": (0, "  100 /sbin/launchd\n"),
                }
            )
        )
        res = checker.preflight(now_iso="2026-12-19T20:00:00Z")
        self.assertEqual(res.status, BrowserHealthStatus.BLOCKED)
        self.assertFalse(res.browser_engine_ready)
        self.assertTrue(any("unavailable" in r.lower() for r in res.reasons))

    def test_blocked_when_critical_memory_pressure_or_low_ram(self) -> None:
        checker = BrowserHealthChecker(
            runner=_fake_runner(
                {
                    "vm_stat": (
                        0,
                        "Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
                        "Pages free:                               5000.\n"
                        "Pages inactive:                           5000.\n",
                    ),
                    "memory_pressure": (0, "System-wide memory free percentage: 8%\n"),
                    "openmausbot browser status": (
                        0,
                        "browser engine: agent-browser 0.39.0; browser: Google Chrome (installed)\n",
                    ),
                    "ps -axo pid,command": (0, "  100 /sbin/launchd\n"),
                }
            )
        )
        res = checker.preflight(now_iso="2026-12-19T20:00:00Z")
        self.assertEqual(res.status, BrowserHealthStatus.BLOCKED)
        self.assertEqual(res.memory_pressure, "critical")
        self.assertLess(res.available_ram_mb or 0, 384)


if __name__ == "__main__":
    unittest.main()
