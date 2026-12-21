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
import time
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


def start(port: int, timeout: float = 60.0, tries: int = 6) -> tuple[subprocess.Popen, str]:
    """Start the tunnel and wait for its public address; Cloudflare's quick-tunnel
    service sometimes refuses a request, so try a few times."""
    for attempt in range(1, tries + 1):
        try:
            return _start_once(port, timeout)
        except RuntimeError as e:
            if attempt == tries:
                raise
            print(f"tunnel: attempt {attempt} failed ({e}); retrying")
            time.sleep(10 * attempt)
    raise AssertionError("unreachable")


def keep(port: int, on_address: Callable[[str], None], check_every: float = 15.0) -> Callable[[], None]:
    """Start the tunnel and restart it whenever cloudflared exits (network drop, sleep).
    Each new address goes to `on_address`. Returns a function that stops it."""
    proc, address = start(port)
    on_address(address)
    stopping = threading.Event()
    current = [proc]

    def watch() -> None:
        while not stopping.wait(check_every):
            if current[0].poll() is None:
                continue
            print("tunnel: cloudflared stopped; starting a new one")
            try:
                current[0], new = start(port)
            except RuntimeError as e:
                print(f"tunnel: could not restart ({e}); trying again shortly")
                continue
            on_address(new)

    threading.Thread(target=watch, daemon=True).start()

    def stop() -> None:
        stopping.set()
        current[0].terminate()

    return stop
