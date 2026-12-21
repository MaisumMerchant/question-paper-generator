"""A Cloudflare quick tunnel: makes the local server reachable from teachers' phones.

`cloudflared tunnel --url http://127.0.0.1:<port>` needs no Cloudflare account and
prints a random https://<words>.trycloudflare.com address. The address changes
every time the tunnel starts, so links sent earlier stop working after a restart.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path

_URL = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
_WINDOWS_PATHS = [Path(r"C:\Program Files (x86)\cloudflared\cloudflared.exe"),
                  Path(r"C:\Program Files\cloudflared\cloudflared.exe")]


def find_cloudflared() -> str:
    found = os.environ.get("QPG_CLOUDFLARED") or shutil.which("cloudflared")
    if found:
        return found
    for p in _WINDOWS_PATHS:
        if p.is_file():
            return str(p)
    raise FileNotFoundError("cloudflared not found: winget install Cloudflare.cloudflared")


def parse_line(line: str) -> tuple[str, str] | None:
    """("url", address) or ("error", message) from one line of cloudflared's log."""
    if "failed to request quick Tunnel" in line or " ERR " in line:
        return "error", line.strip()
    # cloudflared's own API host (api.trycloudflare.com) also shows up in its log
    for m in _URL.finditer(line):
        if not m.group(0).startswith("https://api."):
            return "url", m.group(0)
    return None


def _start_once(port: int, timeout: float) -> tuple[subprocess.Popen, str]:
    proc = subprocess.Popen(
        [find_cloudflared(), "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
    )
    done = threading.Event()
    url: list[str] = []
    error: list[str] = []

    def read() -> None:  # keep draining the pipe for the tunnel's whole life
        assert proc.stdout is not None
        for line in proc.stdout:
            if done.is_set():
                continue
            found = parse_line(line)
            if found:
                (url if found[0] == "url" else error).append(found[1])
                done.set()

    threading.Thread(target=read, daemon=True).start()
    if not done.wait(timeout) or not url:
        proc.terminate()
        raise RuntimeError(error[0] if error else "cloudflared did not report a tunnel address in time")
    return proc, url[0]


def keep(port: int, on_address: Callable[[str], None], check_every: float = 15.0) -> Callable[[], None]:
    """Run the tunnel in the background: start it, and start a new one whenever
    cloudflared exits (network drop, sleep) or Cloudflare refuses a request, waiting
    longer between tries (up to a minute). The local server never waits for it.
    Each new address goes to `on_address`. Returns a function that stops it."""
    stopping = threading.Event()
    current: list[subprocess.Popen] = []

    def run() -> None:
        wait = 10.0
        while not stopping.is_set():
            try:
                proc, address = _start_once(port, timeout=60.0)
            except (RuntimeError, OSError) as e:
                print(f"tunnel: not up yet ({e}); trying again in {wait:.0f}s")
                stopping.wait(wait)
                wait = min(wait * 2, 60.0)
                continue
            wait = 10.0
            current[:] = [proc]
            on_address(address)
            while not stopping.wait(check_every) and proc.poll() is None:
                pass
            if not stopping.is_set():
                print("tunnel: cloudflared stopped; starting a new one")

    threading.Thread(target=run, daemon=True).start()

    def stop() -> None:
        stopping.set()
        for proc in current:
            proc.terminate()

    return stop
