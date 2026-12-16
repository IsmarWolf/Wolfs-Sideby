"""Cloudflare quick tunnel: gives the room a public https address
(https://<words>.trycloudflare.com) without opening router ports and without
an account. Downloads the official cloudflared binary on first use."""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import sys
import urllib.request
from pathlib import Path

BIN_DIR = (Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).parent) / "bin"
RELEASE = "https://github.com/cloudflare/cloudflared/releases/latest/download/"
URL_RE = re.compile(rb"https://([a-z0-9-]+)\.trycloudflare\.com")


def _asset() -> str:
    if sys.platform == "win32":
        return "cloudflared-windows-amd64.exe"
    if sys.platform == "darwin":
        raise RuntimeError("no Mac: instale com 'brew install cloudflared'")
    return "cloudflared-linux-amd64"


def find_or_download() -> str:
    found = shutil.which("cloudflared")
    if found:
        return found
    exe = BIN_DIR / ("cloudflared.exe" if sys.platform == "win32" else "cloudflared")
    if not exe.exists():
        BIN_DIR.mkdir(exist_ok=True)
        tmp = exe.with_suffix(".part")
        urllib.request.urlretrieve(RELEASE + _asset(), tmp)  # official GitHub release, over https
        tmp.replace(exe)
        if sys.platform != "win32":
            os.chmod(exe, 0o755)
    return str(exe)


_job = None


def _die_with_us(pid: int) -> None:
    """Windows: put cloudflared in a job that is killed when this app's process
    ends, even if the app crashes or is killed, so no tunnel is left behind."""
    global _job
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes as wt

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wt.HANDLE
    k32.OpenProcess.restype = wt.HANDLE

    class LIMITS(ctypes.Structure):
        _fields_ = [("a", ctypes.c_int64 * 2), ("LimitFlags", wt.DWORD), ("b", ctypes.c_size_t * 2),
                    ("c", wt.DWORD), ("d", ctypes.c_size_t), ("e", wt.DWORD), ("f", wt.DWORD)]

    class EXT(ctypes.Structure):
        _fields_ = [("basic", LIMITS), ("io", ctypes.c_uint64 * 6), ("g", ctypes.c_size_t * 4)]

    try:
        if _job is None:
            job = k32.CreateJobObjectW(None, None)
            info = EXT()
            info.basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            k32.SetInformationJobObject(wt.HANDLE(job), 9, ctypes.byref(info), ctypes.sizeof(info))
            _job = job  # kept open for the app's whole life; Windows closes it when we die
        h = k32.OpenProcess(0x0101, False, pid)  # PROCESS_SET_QUOTA | PROCESS_TERMINATE
        k32.AssignProcessToJobObject(wt.HANDLE(_job), wt.HANDLE(h))
        k32.CloseHandle(wt.HANDLE(h))
    except Exception:
        pass  # best effort: close() still stops it on a normal exit


class Tunnel:
    def __init__(self) -> None:
        self.proc: asyncio.subprocess.Process | None = None
        self.sub: str | None = None  # "<words>" of <words>.trycloudflare.com

    async def open(self, port: int, wait: float = 40) -> dict:
        try:
            exe = await asyncio.to_thread(find_or_download)
        except Exception as e:
            return {"ok": False, "text": f"Não consegui baixar o cloudflared ({e})."}
        flags = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW
        self.proc = await asyncio.create_subprocess_exec(
            exe, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}",
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE, creationflags=flags)
        _die_with_us(self.proc.pid)
        try:
            async with asyncio.timeout(wait):
                while line := await self.proc.stderr.readline():
                    m = URL_RE.search(line)
                    if m and m.group(1) != b"api":
                        self.sub = m.group(1).decode()
                        break
        except TimeoutError:
            pass
        if not self.sub:
            await self.close()
            return {"ok": False, "text": "O túnel do Cloudflare não abriu. Use a mesma rede ou uma VPN."}
        asyncio.create_task(self._drain())
        await self._wait_dns(f"{self.sub}.trycloudflare.com")
        return {"ok": True, "sub": self.sub, "url": f"https://{self.sub}.trycloudflare.com"}

    @staticmethod
    async def _wait_dns(host: str, wait: float = 90) -> None:
        """A new tunnel name takes ~30-60 s to exist. Asking too early makes DNS
        cache "does not exist" for a while, so ask Cloudflare's DNS over HTTPS
        (not the system resolver) and hand out the invite only once it resolves."""
        import aiohttp
        end = asyncio.get_running_loop().time() + wait
        async with aiohttp.ClientSession() as s:
            while asyncio.get_running_loop().time() < end:
                try:
                    async with s.get("https://cloudflare-dns.com/dns-query", params={"name": host, "type": "A"},
                                     headers={"accept": "application/dns-json"}, timeout=aiohttp.ClientTimeout(total=5)) as r:
                        if (await r.json(content_type=None)).get("Answer"):
                            return
                except Exception:
                    pass
                await asyncio.sleep(3)

    async def _drain(self) -> None:
        # keep reading cloudflared's log so its pipe never fills up and blocks it
        try:
            while self.proc and await self.proc.stderr.readline():
                pass
        except Exception:
            pass

    async def close(self) -> None:
        if self.proc and self.proc.returncode is None:
            self.proc.terminate()
            try:
                await asyncio.wait_for(self.proc.wait(), 5)
            except Exception:
                self.proc.kill()
        self.proc = None
        self.sub = None
