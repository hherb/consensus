"""Child-process clean-up shared by the sandbox and the package installer."""

import asyncio
from typing import Optional


async def kill_if_running(proc: Optional[asyncio.subprocess.Process]) -> None:
    """Kill and reap *proc* unless it has already exited (or never started).

    Called from ``finally`` blocks so timeouts *and* task cancellation both
    leave no child process running.

    Args:
        proc: The subprocess, or None if launching it failed.
    """
    if proc is not None and proc.returncode is None:
        proc.kill()
        await proc.wait()
