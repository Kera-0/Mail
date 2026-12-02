"""Launch one local, visible registration browser without exposing secrets in argv."""

import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).parent


def launch_worker(job_id: str, api_token: str, timeout_seconds: int):
    # Playwright runs in a separate process: no Windows ASGI event-loop dependency.
    import playwright.sync_api  # noqa: F401
    subprocess.Popen(
        [sys.executable, str(ROOT / "ea_registration_worker.py"), job_id, str(timeout_seconds)],
        cwd=ROOT, env={**os.environ, "NOTLETTERS_TOKEN": api_token},
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
