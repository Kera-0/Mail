"""Prepare Mail's own environment and start the application."""

import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import venv


ROOT = Path(__file__).resolve().parent
ENV = ROOT / ".venv"
PYTHON = ENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
REQUIREMENTS = ROOT / "requirements.txt"
STAMP = ENV / ".mail-requirements.sha256"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--reload", action="store_true")
    parser.add_argument("--install", action="store_true")
    args = parser.parse_args()

    if not PYTHON.is_file():
        print("Creating Mail environment: .venv", flush=True)
        venv.EnvBuilder(with_pip=True).create(ENV)

    fingerprint = hashlib.sha256(REQUIREMENTS.read_bytes()).hexdigest()
    installed = STAMP.read_text().strip() if STAMP.exists() else ""
    dependencies_ok = subprocess.run(
        [str(PYTHON), "-c", "import fastapi, uvicorn, httpx, dotenv, playwright"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        cwd=ROOT,
    ).returncode == 0
    if args.install or fingerprint != installed or not dependencies_ok:
        print("Installing Mail dependencies...", flush=True)
        subprocess.run(
            [str(PYTHON), "-m", "pip", "install", "-r", str(REQUIREMENTS)],
            cwd=ROOT,
            check=True,
        )
        STAMP.write_text(fingerprint, encoding="ascii")

    if args.install:
        return 0

    print(f"Interface: http://{args.host}:{args.port}", flush=True)
    print(f"Swagger:   http://{args.host}:{args.port}/docs", flush=True)
    print("Stop: Ctrl+C", flush=True)
    command = [str(PYTHON), "-m", "uvicorn", "main:app",
               "--host", args.host, "--port", str(args.port)]
    if args.reload:
        command.append("--reload")
    try:
        return subprocess.call(command, cwd=ROOT)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except subprocess.CalledProcessError as exc:
        raise SystemExit(exc.returncode)
