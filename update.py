"""Self-update from the GitHub releases: check the latest version, download Sideby.zip and
swap the files after the app closes (a small .bat waits for us to exit). config.json is kept."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import aiohttp

VERSION = "1.7"
REPO = "IsmarWolf/Wolfs-Sideby"
ASSET = "Sideby.zip"


def _ver(tag: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", tag or "")) or (0,)


def can_update() -> bool:
    return sys.platform == "win32" and bool(getattr(sys, "frozen", False))


async def check() -> dict:
    """{'current', 'latest', 'newer', 'url', 'notes'}; latest None when GitHub can't be reached."""
    out = {"current": VERSION, "latest": None, "newer": False, "url": None, "can_update": can_update()}
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as s:
            async with s.get(f"https://api.github.com/repos/{REPO}/releases/latest",
                             headers={"User-Agent": "Sideby", "Accept": "application/vnd.github+json"}) as r:
                if r.status != 200:
                    return out
                data = await r.json()
    except Exception:
        return out
    tag = data.get("tag_name") or ""
    url = next((a.get("browser_download_url") for a in data.get("assets") or [] if a.get("name") == ASSET), None)
    out.update(latest=tag.lstrip("v"), url=url, newer=bool(url) and _ver(tag) > _ver(VERSION))
    return out


async def download(url: str) -> Path:
    """Download and unpack the release; returns the folder holding the new Sideby.exe."""
    work = Path(tempfile.mkdtemp(prefix="sideby-update-"))
    zpath = work / ASSET
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=600)) as s:
        async with s.get(url, headers={"User-Agent": "Sideby"}) as r:
            r.raise_for_status()
            with open(zpath, "wb") as f:
                async for chunk in r.content.iter_chunked(1 << 16):
                    f.write(chunk)
    with zipfile.ZipFile(zpath) as z:
        for n in z.namelist():  # no "..\" tricks: everything must stay inside the work folder
            if not (work / n).resolve().is_relative_to(work.resolve()):
                raise ValueError("zip inválido")
        z.extractall(work / "new")
    exe = next((work / "new").rglob("Sideby.exe"), None)
    if not exe:
        raise ValueError("Sideby.exe não está no zip")
    return exe.parent


def launch_swap(new_dir: Path, app_dir: Path, pid: int) -> None:
    """Start the NEW Sideby.exe in 'finish update' mode: it waits for us to exit, copies itself over
    the app folder and opens the updated app."""
    # the old app's own options (e.g. --port) go along, so it reopens the same way
    subprocess.Popen([str(new_dir / "Sideby.exe"), "--finish-update", str(app_dir), str(pid), *sys.argv[1:]],
                     creationflags=0x00000008 | 0x00000200, close_fds=True, cwd=str(new_dir))  # detached, own group


def finish(app_dir: str, pid: int, args: list[str]) -> None:
    """Runs inside the downloaded copy. config.json and bin/ (cloudflared) in the app folder stay."""
    import shutil
    import time
    src, dst = Path(sys.executable).parent, Path(app_dir)
    log = open(src.parent / "atualizar.log", "a", encoding="utf-8")
    try:
        k32 = __import__("ctypes").windll.kernel32
        h = k32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if h:
            k32.WaitForSingleObject(h, 60000)
            k32.CloseHandle(h)
        for f in src.rglob("*"):
            rel = f.relative_to(src)
            if f.is_dir() or rel.parts[0] in ("config.json", "bin"):
                continue
            (dst / rel).parent.mkdir(parents=True, exist_ok=True)
            for tries in range(10):  # the old exe may take a moment to let go of its files
                try:
                    shutil.copy2(f, dst / rel)
                    break
                except PermissionError:
                    time.sleep(0.5)
            else:
                raise PermissionError(f"não deu para substituir {rel}")
        print("ok", src, "->", dst, file=log)
        subprocess.Popen([str(dst / "Sideby.exe"), *args], creationflags=0x00000008, close_fds=True, cwd=str(dst))
    except Exception as e:
        print("erro:", repr(e), file=log)
    finally:
        log.close()
