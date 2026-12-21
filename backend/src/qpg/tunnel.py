"""A Cloudflare quick tunnel: makes the local server reachable from teachers' phones.

A quick tunnel needs no Cloudflare account and gets a random
https://<words>.trycloudflare.com address, which changes every time the tunnel
starts, so links sent earlier stop working after a restart.

We ask Cloudflare for the tunnel ourselves and then run cloudflared with it, instead
of `cloudflared tunnel --url`: Cloudflare's tunnel service answers on two addresses,
one of which does not respond from some networks, and cloudflared's own request
waits on that one until it times out, while ours moves on to the next address.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import urllib.request
from collections.abc import Callable
from pathlib import Path

from . import settings

QUICK_TUNNEL_API = "https://api.trycloudflare.com/tunnel"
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


def request_quick_tunnel(timeout: float = 20.0) -> dict:
    """Ask Cloudflare for a quick tunnel: {"id", "hostname", "account_tag", "secret"}.
    Each of the service's addresses gets `timeout` seconds before the next is tried."""
    req = urllib.request.Request(QUICK_TUNNEL_API, data=b"", method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "qpg-tunnel"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = json.load(resp)
    if not body.get("success"):
        raise RuntimeError(f"Cloudflare refused a quick tunnel: {body.get('errors')}")
    return body["result"]


def is_connected(line: str) -> bool:
    """cloudflared's log line once the tunnel is serving traffic."""
    return "Registered tunnel connection" in line


def _start_once(port: int, timeout: float) -> tuple[subprocess.Popen, str]:
    t = request_quick_tunnel()
    creds = settings.STORAGE_DIR / "tunnel-credentials.json"  # holds the tunnel secret; storage/ is not in git
    creds.parent.mkdir(parents=True, exist_ok=True)
    creds.write_text(json.dumps({"AccountTag": t["account_tag"], "TunnelSecret": t["secret"], "TunnelID": t["id"]}))
    proc = subprocess.Popen(
        [find_cloudflared(), "tunnel", "--no-autoupdate", "run", "--credentials-file", str(creds),
         "--url", f"http://127.0.0.1:{port}", t["id"]],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
    )
    connected = threading.Event()

    def read() -> None:  # keep draining the pipe for the tunnel's whole life
        assert proc.stdout is not None
        for line in proc.stdout:
            if not connected.is_set() and is_connected(line):
                connected.set()

    threading.Thread(target=read, daemon=True).start()
    if not connected.wait(timeout):
        proc.terminate()
        raise RuntimeError("cloudflared did not connect the tunnel in time")
    return proc, f"https://{t['hostname']}"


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
            except (RuntimeError, OSError, ValueError, KeyError) as e:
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
