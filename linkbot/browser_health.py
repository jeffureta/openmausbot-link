"""Read-only browser health and memory-pressure preflight checker for linkbot."""

from __future__ import annotations

import re
import subprocess
from typing import Callable

from linkbot.models import BrowserHealthStatus, BrowserPreflightResult
from linkbot.store import utc_now_iso

CommandRunner = Callable[[list[str]], tuple[int, str]]

CRITICAL_RAM_MB = 384
WARN_RAM_MB = 768

_PAGE_SIZE_RE = re.compile(r"page size of (\d+) bytes", re.IGNORECASE)
_PAGES_FREE_RE = re.compile(r"Pages free:\s+(\d+)\.")
_PAGES_INACTIVE_RE = re.compile(r"Pages inactive:\s+(\d+)\.")
_FREE_PCT_RE = re.compile(r"System-wide memory free percentage:\s+(\d+)%", re.IGNORECASE)


def _default_runner(cmd: list[str]) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        combined = f"{proc.stdout or ''}\n{proc.stderr or ''}".strip()
        return proc.returncode, combined
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)


class BrowserHealthChecker:
    """Performs read-only RAM, browser-engine, and stale-process diagnostics."""

    def __init__(self, runner: CommandRunner | None = None) -> None:
        self._runner = runner or _default_runner

    def preflight(self, *, now_iso: str | None = None) -> BrowserPreflightResult:
        now = now_iso or utc_now_iso()
        reasons: list[str] = []
        recommendations: list[str] = []

        available_ram_mb = self._read_available_ram_mb()
        memory_pressure = self._read_memory_pressure()
        browser_engine_ready, engine_msg = self._check_browser_engine()
        stale_count = self._count_stale_browser_processes()

        status = BrowserHealthStatus.READY

        if not browser_engine_ready:
            status = BrowserHealthStatus.BLOCKED
            reasons.append(f"Browser engine unavailable: {engine_msg}")
            recommendations.append("Restart OpenMausBot or run `openmausbot browser install`.")

        if memory_pressure == "critical":
            status = BrowserHealthStatus.BLOCKED
            reasons.append("Critical macOS memory pressure detected.")
            recommendations.append("Close heavy apps/tabs to free RAM before launching Chrome.")
        elif available_ram_mb is not None and available_ram_mb < CRITICAL_RAM_MB:
            status = BrowserHealthStatus.BLOCKED
            reasons.append(f"Available RAM ({available_ram_mb} MB) is below critical threshold ({CRITICAL_RAM_MB} MB).")
            recommendations.append("Free memory before launching agent-browser.")

        if status != BrowserHealthStatus.BLOCKED:
            if memory_pressure == "warn":
                status = BrowserHealthStatus.DEGRADED
                reasons.append("Elevated macOS memory pressure detected.")
                recommendations.append("Use a single tab and avoid parallel browser actions.")
            if available_ram_mb is not None and available_ram_mb < WARN_RAM_MB:
                status = BrowserHealthStatus.DEGRADED
                reasons.append(
                    f"Available RAM ({available_ram_mb} MB) is below recommended threshold ({WARN_RAM_MB} MB)."
                )
                recommendations.append("Keep LinkedIn checks sequential and single-tab.")
            if stale_count > 0:
                status = BrowserHealthStatus.DEGRADED
                reasons.append(f"Detected {stale_count} running/stale agent-browser process(es).")
                recommendations.append("Restart OpenMausBot Desktop App if browser actions drop.")

        return BrowserPreflightResult(
            status=status,
            available_ram_mb=available_ram_mb,
            memory_pressure=memory_pressure,
            browser_engine_ready=browser_engine_ready,
            stale_browser_processes=stale_count,
            reasons=reasons,
            recommendations=recommendations,
            checked_at=now,
        )

    def _read_available_ram_mb(self) -> int | None:
        rc, out = self._runner(["vm_stat"])
        if rc != 0 or not out:
            return None
        ps_match = _PAGE_SIZE_RE.search(out)
        page_size = int(ps_match.group(1)) if ps_match else 16384
        free_match = _PAGES_FREE_RE.search(out)
        inactive_match = _PAGES_INACTIVE_RE.search(out)
        if not free_match and not inactive_match:
            return None
        pages = (int(free_match.group(1)) if free_match else 0) + (
            int(inactive_match.group(1)) if inactive_match else 0
        )
        return (pages * page_size) // (1024 * 1024)

    def _read_memory_pressure(self) -> str:
        rc, out = self._runner(["memory_pressure"])
        if rc != 0 or not out:
            return "unknown"
        match = _FREE_PCT_RE.search(out)
        if not match:
            return "unknown"
        free_pct = int(match.group(1))
        if free_pct <= 12:
            return "critical"
        if free_pct <= 28:
            return "warn"
        return "normal"

    def _check_browser_engine(self) -> tuple[bool, str]:
        rc, out = self._runner(["openmausbot", "browser", "status"])
        lowered = out.lower()
        if rc == 0 and "unavailable" not in lowered:
            return True, out
        return False, out or f"exit {rc}"

    def _count_stale_browser_processes(self) -> int:
        rc, out = self._runner(["ps", "-axo", "pid,command"])
        if rc != 0 or not out:
            return 0
        count = 0
        for line in out.splitlines():
            if "agent-browser" in line and "grep" not in line:
                count += 1
        return count
