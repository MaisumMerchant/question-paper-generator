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


def start(port: int, timeout: float = 60.0) -> tuple[subprocess.Popen, str]:
    """Start the tunnel and wait for its public address."""
    proc = subprocess.Popen(
        [find_cloudflared(), "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
    )
    found = threading.Event()
    url: list[str] = []

    def read() -> None:  # keep draining the pipe for the tunnel's whole life
        assert proc.stdout is not None
        for line in proc.stdout:
            m = _URL.search(line)
            if m and not url:
                url.append(m.group(0))
                found.set()

    threading.Thread(target=read, daemon=True).start()
    if not found.wait(timeout):
        proc.terminate()
        raise RuntimeError("cloudflared did not report a tunnel address in time")
    return proc, url[0]
