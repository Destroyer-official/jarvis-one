"""Bounded download probes. Only fixed endpoints and fixed shell code are permitted."""
import asyncio
import math
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import httpx

_SIZE = 5_000_000
_URL = f"https://speed.cloudflare.com/__down?bytes={_SIZE}"
_PS = """
$ErrorActionPreference = 'Stop'
$client = New-Object System.Net.WebClient
try {
    $watch = [Diagnostics.Stopwatch]::StartNew()
    $data = $client.DownloadData('https://speed.cloudflare.com/__down?bytes=5000000')
    $watch.Stop()
    Write-Output $data.Length
    Write-Output $watch.Elapsed.TotalSeconds.ToString([Globalization.CultureInfo]::InvariantCulture)
} finally { $client.Dispose() }
"""


def _rate(size, seconds):
    if size != _SIZE or seconds <= 0:
        raise ValueError("Incomplete download or invalid elapsed time")
    return size * 8 / seconds / 1e6


def _powershell():
    exe = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    if os.name != "nt" or not exe.is_file():
        raise RuntimeError("PowerShell unavailable")
    proc = subprocess.run(
        [exe, "-NoProfile", "-NonInteractive", "-Command", _PS],
        capture_output=True, text=True, timeout=12, check=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    size, elapsed = proc.stdout.strip().splitlines()
    return _rate(int(size), float(elapsed))


async def _download():
    async with httpx.AsyncClient(timeout=8) as client:
        async with client.stream("GET", _URL, headers={"Cache-Control": "no-cache"}) as response:
            response.raise_for_status()
            size = 0
            async for chunk in response.aiter_raw():
                size += len(chunk)
                if size > _SIZE:
                    raise ValueError("Unexpected download size")
            return _rate(size, response.elapsed.total_seconds())


async def _fast():
    from playwright.async_api import async_playwright

    async with async_playwright() as driver:
        browser = await driver.chromium.launch(channel=os.getenv("JARVIS_BROWSER_CHANNEL", "chrome"))
        try:
            page = await browser.new_page(locale="en-US")
            await page.goto("https://fast.com/en/", wait_until="domcontentloaded", timeout=10000)
            value = page.locator("#speed-value.succeeded")
            raw = await value.inner_text(timeout=25000)
            unit = (await page.locator("#speed-units").inner_text(timeout=1500)).strip().lower()
            return float(raw.replace(",", "")) * {"kbps": .001, "mbps": 1, "gbps": 1000}[unit]
        finally:
            await browser.close()


async def measure_download(method="auto"):
    """Retry a failed automatic transfer once. Never silently substitute a requested provider."""
    if method not in ("auto", "fast.com", "powershell"):
        return {"ok": False, "error": "Unsupported download test method"}
    attempts = []
    for _ in range(2 if method == "auto" else 1):
        try:
            if method == "fast.com":
                rate = await asyncio.wait_for(_fast(), 42)
            elif method == "powershell":
                rate = await asyncio.to_thread(_powershell)
            else:
                rate = await asyncio.wait_for(_download(), 12)
            if not math.isfinite(rate) or rate <= 0:
                raise ValueError("Invalid speed")
            return dict(ok=True, download_mbps=rate, method=method, attempts=len(attempts)+1,
                        source="Fast.com" if method == "fast.com" else "Cloudflare (5 MB transfer)",
                        measured_at=datetime.now(timezone.utc).isoformat())
        except Exception as exc:
            attempts.append(type(exc).__name__)
    return {"ok": False, "error": "Download measurement failed: " + ", ".join(attempts)}

