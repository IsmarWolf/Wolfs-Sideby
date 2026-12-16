"""Synko - desktop app entry point.

Runs a small local server (127.0.0.1 only) that:
  * shows the window (an Edge/Chrome "app" window with the UI in web/),
  * reads what is playing on this PC (nowplaying.py),
  * opens songs in Spotify / YouTube Music when asked,
  * and, if you create a room, hosts the room for your friends (room.py).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.parse as up
import urllib.request
import webbrowser
from pathlib import Path

from aiohttp import WSMsgType, web

from nowplaying import NowPlaying
from resolver import Resolver, norm
from room import Room, make_img_proxy, new_code, sniff_image
from tunnel import Tunnel
from upnp import PortMapping, is_public_ip

HERE = Path(__file__).parent
WEB_DIR = HERE / "web"
# the .exe unpacks to a temp folder: keep settings next to the .exe itself
APP_DIR = Path(sys.executable).parent if getattr(sys, "frozen", False) else HERE
CONFIG = APP_DIR / "config.json"
LOCAL_PORT = 8765
DEFAULTS = {
    "name": "",
    "service": "youtube_music",  # or "spotify"
    "host_port": 5050,
    "upnp": False,  # optional, in the advanced settings
    "last_room": "",
    "last_code": "",
    "listen_along": True,
    "auto_share": False,
    "spotify_client_id": "",
    "spotify_client_secret": "",
}

OPEN_HOSTS = {
    "open.spotify.com", "music.youtube.com", "www.youtube.com", "youtube.com",
    "m.youtube.com", "song.link", "album.link", "music.apple.com",
    "www.deezer.com", "deezer.com",
}
SPOTIFY_URI = re.compile(r"^spotify:(track|album|playlist|artist|search):[A-Za-z0-9%:+._-]+$")


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    try:
        cfg.update(json.loads(CONFIG.read_text(encoding="utf-8")))
    except Exception:
        pass
    return cfg


def save_config(cfg: dict) -> None:
    try:
        CONFIG.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def local_ips() -> list[str]:
    ips: list[str] = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ips.append(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
    except Exception:
        pass
    return ips


ALPHA = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # same letters as room codes (no 0/O/1/I)


def invite_code(room: str, port: int, ips: list[str]) -> str:
    """The one code friends type to join: room code + base32(port + host IPv4s)."""
    raw = port.to_bytes(2, "big") + b"".join(socket.inet_aton(ip) for ip in ips[:4])
    bits = "".join(f"{b:08b}" for b in raw)
    bits += "0" * (-len(bits) % 5)
    return room + "".join(ALPHA[int(bits[i:i + 5], 2)] for i in range(0, len(bits), 5))


def safe_to_open(url: str) -> bool:
    if SPOTIFY_URI.match(url):
        return True
    p = up.urlparse(url)
    return p.scheme == "https" and (p.hostname or "").lower() in OPEN_HOSTS


def open_link(url: str) -> None:
    if sys.platform == "win32":
        os.startfile(url)  # type: ignore[attr-defined]  # default app: Spotify / browser
    elif sys.platform == "darwin":
        subprocess.Popen(["open", url])
    else:
        webbrowser.open(url)


class Agent:
    def __init__(self, port: int) -> None:
        self.port = port
        self.cfg = load_config()
        self.np = NowPlaying()
        self.resolver = Resolver()
        self._spotify_keys()
        self.room: Room | None = None
        self.room_runner: web.AppRunner | None = None
        self.mapping: PortMapping | None = None
        self.tunnel = Tunnel()
        self.hosting: dict | None = None
        self.allowed_origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}

    def _spotify_keys(self) -> None:
        self.resolver.spotify_id = str(self.cfg.get("spotify_client_id") or "").strip()
        self.resolver.spotify_secret = str(self.cfg.get("spotify_client_secret") or "").strip()

    # ----- security: only our own window may call the local API -----
    def _check(self, request: web.Request) -> None:
        if request.headers.get("Origin") not in self.allowed_origins:
            raise web.HTTPForbidden(text="origin")

    async def index(self, request: web.Request) -> web.Response:
        resp = web.FileResponse(WEB_DIR / "index.html")
        resp.headers["Cache-Control"] = "no-store"
        return resp

    async def info(self, request: web.Request) -> web.Response:
        return web.json_response({
            "mode": "app",
            "config": self.cfg,
            "hosting": self.hosting,
            "nowplaying": {"available": self.np.available, "error": self.np.error},
        })

    async def set_config(self, request: web.Request) -> web.Response:
        self._check(request)
        data = await request.json()
        for k in DEFAULTS:
            if k in data:
                self.cfg[k] = data[k]
        save_config(self.cfg)
        self._spotify_keys()
        return web.json_response({"ok": True, "config": self.cfg})

    async def open_url(self, request: web.Request) -> web.Response:
        self._check(request)
        data = await request.json()
        url = str(data.get("url") or "")
        if not safe_to_open(url):
            return web.json_response({"ok": False, "error": "link não permitido"}, status=400)
        if data.get("pause_first"):
            await self.np.pause_all()
        try:
            if not await self._play_in_window(url):
                open_link(url)
        except Exception as e:
            return web.json_response({"ok": False, "error": str(e)}, status=500)
        if data.get("pause_first"):
            asyncio.create_task(self.np.play_after_open(url))
        return web.json_response({"ok": True})

    async def _play_in_window(self, url: str) -> bool:
        """YouTube links play in one tab of the app's own browser profile, which
        allows autoplay. The default browser often opens them in a background
        tab that stays silent (Firefox blocks autoplay there)."""
        host = (up.urlparse(url).hostname or "").lower()
        if not host.endswith("youtube.com"):
            return False
        base = f"http://127.0.0.1:{CDP_PORT}/json"
        try:
            s = await self.resolver._http()
            async with s.get(base, timeout=2) as r:
                tabs = await r.json(content_type=None)
            for t in tabs:  # one player tab: close the previous song
                if t.get("type") == "page" and "youtube.com" in (t.get("url") or ""):
                    async with s.get(f"{base}/close/{t['id']}", timeout=2):
                        pass
            async with s.put(f"{base}/new?{up.quote(url, safe='')}", timeout=3) as r:
                return r.status == 200
        except Exception:
            return False

    async def _yt(self, js: str):
        """Run JS in the app's YouTube player tab (CDP). None if there is no tab."""
        try:
            s = await self.resolver._http()
            async with s.get(f"http://127.0.0.1:{CDP_PORT}/json", timeout=2) as r:
                tabs = await r.json(content_type=None)
            tab = next((t for t in tabs if t.get("type") == "page" and "youtube.com/watch" in (t.get("url") or "")), None)
            if not tab:
                return None
            async with s.ws_connect(tab["webSocketDebuggerUrl"], timeout=3) as ws:
                await ws.send_json({"id": 1, "method": "Runtime.evaluate",
                                    "params": {"expression": js, "returnByValue": True, "awaitPromise": True}})
                async for msg in ws:
                    data = json.loads(msg.data)
                    if data.get("id") == 1:
                        return ((data.get("result") or {}).get("result") or {}).get("value")
        except Exception:
            return None

    async def local_cover(self, request: web.Request) -> web.Response:
        data = self.np.cover
        if not data:
            raise web.HTTPNotFound()
        return web.Response(body=data, content_type=sniff_image(data) or "image/jpeg",
                            headers={"Cache-Control": "max-age=3600"})

    async def control(self, request: web.Request) -> web.Response:
        self._check(request)
        data = await request.json()
        action, pos = data.get("action"), data.get("pos")
        if action == "toggle":
            return web.json_response({"ok": await self.np.toggle()})
        if action not in ("play", "pause", "seek"):
            return web.json_response({"ok": False}, status=400)
        if pos is not None:
            pos = float(pos)
        js = {"play": "v.play()", "pause": "v.pause()", "seek": f"v.currentTime={pos}"}[action]
        ok = await self._yt(f"(()=>{{const v=document.querySelector('video'); if(!v) return false; {js}; return true}})()")
        if not ok:
            ok = await self.np.control(action, pos)
        return web.json_response({"ok": ok})

    async def window(self, request: web.Request) -> web.Response:
        self._check(request)
        mini = bool((await request.json()).get("mini"))
        ok = await asyncio.to_thread(set_window_mode, mini)
        return web.json_response({"ok": ok})

    async def host(self, request: web.Request) -> web.Response:
        self._check(request)
        data = await request.json()
        port = int(data.get("port") or self.cfg["host_port"])
        if port in BROWSER_BLOCKED or not 1024 <= port <= 65535:
            free = next(p for p in range(5050, 5150) if p not in BROWSER_BLOCKED and not port_in_use(p))
            return web.json_response({"ok": False, "port_busy": True, "suggest": free,
                                      "error": f"Os navegadores bloqueiam a porta {port}."}, status=400)
        use_upnp = bool(data.get("upnp", False))
        if self.hosting:
            return web.json_response({"ok": True, "hosting": self.hosting})
        self.room = Room(self.resolver, code=new_code())
        self.room_runner = web.AppRunner(self.room.make_app())
        await self.room_runner.setup()
        try:
            await web.TCPSite(self.room_runner, "0.0.0.0", port).start()
        except OSError:
            await self.room_runner.cleanup()
            self.room = self.room_runner = None
            free = next((p for p in range(port + 1, port + 50) if p not in BROWSER_BLOCKED and not port_in_use(p)), None)
            return web.json_response({"ok": False, "port_busy": True, "suggest": free,
                                      "error": f"A porta {port} já está em uso por outro programa."}, status=400)
        self.cfg.update(host_port=port, upnp=use_upnp)
        save_config(self.cfg)
        public_ip, tun = await asyncio.gather(self._public_ip(), self.tunnel.open(port))
        upnp_res = None
        if use_upnp:
            self.mapping = PortMapping()
            upnp_res = await asyncio.to_thread(self.mapping.open, port)
        ips = [ip for ip in local_ips() + [public_ip] if ip and re.fullmatch(r"[\d.]+", ip)]
        self.hosting = {
            # "<room+ips>.<tunnel words>": friends try the Cloudflare address first
            "invite": invite_code(self.room.code, port, list(dict.fromkeys(ips))) + ("." + tun["sub"] if tun["ok"] else ""),
            "tunnel": tun,
            "port": port,
            "code": self.room.code,
            "public_ip": public_ip,
            "local_ips": local_ips(),
            "upnp": upnp_res,
            "cgnat": bool(upnp_res and upnp_res.get("external_ip")
                          and not is_public_ip(upnp_res["external_ip"])),
        }
        return web.json_response({"ok": True, "hosting": self.hosting})

    async def stop_host(self, request: web.Request) -> web.Response:
        self._check(request)
        await self._stop_room()
        return web.json_response({"ok": True})

    async def _stop_room(self) -> None:
        if self.mapping:
            await asyncio.to_thread(self.mapping.close)
            self.mapping = None
        await self.tunnel.close()
        if self.room:
            await self.room.close()
        if self.room_runner:
            await self.room_runner.cleanup()
        self.room = self.room_runner = None
        self.hosting = None

    async def _public_ip(self) -> str | None:
        for url in ("https://api.ipify.org", "https://ifconfig.me/ip"):
            try:
                s = await self.resolver._http()
                async with s.get(url, timeout=6) as r:
                    if r.status == 200:
                        ip = (await r.text()).strip()
                        if re.fullmatch(r"[0-9a-fA-F:.]+", ip):
                            return ip
            except Exception:
                continue
        return None

    async def ws_local(self, request: web.Request) -> web.WebSocketResponse:
        self._check(request)
        ws = web.WebSocketResponse(heartbeat=20, compress=False)
        await ws.prepare(request)

        async def pump() -> None:
            last = None
            while not ws.closed:
                track = await self.np.get()
                if track:
                    yt = await self._yt(YT_STATE)
                    if yt and (yt["ad"] or norm(yt["title"]) == norm(track["title"])):
                        # the tab knows the exact position, and whether an ad is on
                        track.update(position=yt["pos"], duration=yt["dur"] or track["duration"],
                                     playing=yt["playing"], ad=yt["ad"])
                payload = json.dumps({"type": "nowplaying", "track": track, "t": time.time()})
                if payload != last:
                    await ws.send_str(payload)
                    last = payload
                await asyncio.sleep(1.0)

        task = asyncio.create_task(pump())
        try:
            async for msg in ws:
                if msg.type == WSMsgType.ERROR:
                    break
        finally:
            task.cancel()
        return ws

    def make_app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/", self.index)
        app.router.add_get("/api/info", self.info)
        app.router.add_post("/api/config", self.set_config)
        app.router.add_post("/api/open", self.open_url)
        app.router.add_post("/api/host", self.host)
        app.router.add_post("/api/stop_host", self.stop_host)
        app.router.add_get("/ws/local", self.ws_local)
        app.router.add_get("/api/cover/local", self.local_cover)
        app.router.add_post("/api/control", self.control)
        app.router.add_post("/api/window", self.window)
        app.router.add_get("/api/img", make_img_proxy(self.resolver))
        return app

    async def shutdown(self) -> None:
        await self._stop_room()
        await self.resolver.close()


WINDOW_TITLE = "Synko"
NORMAL_SIZE = (420, 780)
MINI_SIZE = (400, 132)
# ads differ per person and would break the sync: skip them when YouTube lets us,
# and report them so the app waits and then jumps back to the room's position
YT_STATE = """(()=>{const v=document.querySelector('video'); if(!v) return null;
  const ad=!!document.querySelector('.ad-showing, .ad-interrupting');
  const sk=document.querySelector('.ytp-skip-ad-button, .ytp-ad-skip-button, .ytp-ad-skip-button-modern'); if(ad&&sk) sk.click();
  const t=(navigator.mediaSession&&navigator.mediaSession.metadata&&navigator.mediaSession.metadata.title)||'';
  return {ad, pos:v.currentTime, dur:isFinite(v.duration)?v.duration:null, playing:!v.paused, title:t};})()"""
# shortcut: debug port lets local programs drive the app's own browser profile (not the user's); fine for a home PC
CDP_PORT = 9339


def set_window_mode(mini: bool) -> bool:
    """Mini player: small and always on top. Windows only."""
    if sys.platform != "win32":
        return False
    import ctypes
    import ctypes.wintypes as wt

    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    exact: list[int] = []
    loose: list[int] = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def each(hwnd, _lp):
        if user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            if buf.value == WINDOW_TITLE:
                exact.append(hwnd)
            elif buf.value.startswith(WINDOW_TITLE):
                loose.append(hwnd)
        return True

    user32.EnumWindows(each, 0)
    found = exact or loose
    if not found:
        return False
    hwnd = found[0]
    try:
        scale = user32.GetDpiForWindow(hwnd) / 96
    except Exception:
        scale = 1.0
    rect = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    w, h = MINI_SIZE if mini else NORMAL_SIZE
    HWND_TOPMOST, HWND_NOTOPMOST, SWP_SHOWWINDOW = -1, -2, 0x0040
    user32.SetWindowPos(hwnd, HWND_TOPMOST if mini else HWND_NOTOPMOST,
                        rect.left, rect.top, int(w * scale), int(h * scale), SWP_SHOWWINDOW)
    return True


def find_browser() -> str | None:
    if sys.platform != "win32":
        return shutil.which("microsoft-edge") or shutil.which("google-chrome") or shutil.which("chromium")
    candidates = [shutil.which("msedge"), shutil.which("chrome")]
    for env in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        base = os.environ.get(env)
        if base:
            candidates += [
                os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"),
                os.path.join(base, "Google", "Chrome", "Application", "chrome.exe"),
            ]
    for c in candidates:
        if c and os.path.exists(c):
            return c
    return None


def open_window(url: str) -> subprocess.Popen | None:
    exe = find_browser()
    if exe:
        base = os.environ.get("LOCALAPPDATA") or str(Path.home())
        profile = os.path.join(base, "Synko", "janela")
        old = os.path.join(base, "MusicaJunto", "janela")
        if os.path.isdir(old) and not os.path.exists(profile):
            try:  # keep the YouTube login made under the old name
                os.makedirs(os.path.dirname(profile), exist_ok=True)
                os.replace(old, profile)
            except OSError:
                pass
        try:
            return subprocess.Popen([
                exe, f"--app={url}", f"--user-data-dir={profile}",
                f"--window-size={NORMAL_SIZE[0]},{NORMAL_SIZE[1]}", "--no-first-run", "--no-default-browser-check",
                "--autoplay-policy=no-user-gesture-required", f"--remote-debugging-port={CDP_PORT}",
            ])
        except Exception:
            pass
    webbrowser.open(url)
    return None


# ports Chrome/Edge/Firefox refuse to connect to (ERR_UNSAFE_PORT), from 1024 up
BROWSER_BLOCKED = {1719, 1720, 1723, 2049, 3659, 4045, 4190, 5060, 5061, 6000, 6566,
                   6665, 6666, 6667, 6668, 6669, 6679, 6697, 10080}


def is_ours(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/info", timeout=2) as r:
            return json.load(r).get("mode") == "app"
    except Exception:
        return False


def port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


async def run(args) -> None:
    url = f"http://127.0.0.1:{args.port}/"
    if port_in_use(args.port):
        if is_ours(args.port):
            print("O app já está aberto; abrindo a janela.")
            if not args.no_window:
                open_window(url)
            return
        # another program took our port: use the next free one
        args.port = next(p for p in range(args.port + 1, args.port + 100) if p not in BROWSER_BLOCKED and not port_in_use(p))
        url = f"http://127.0.0.1:{args.port}/"
    agent = Agent(args.port)
    runner = web.AppRunner(agent.make_app())
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", args.port).start()
    print(f"Synko rodando em {url}")
    if not agent.np.available:
        print("Aviso:", agent.np.error)
    try:
        proc = None if args.no_window else open_window(url)
        started = time.time()
        if proc:
            await asyncio.to_thread(proc.wait)
            if time.time() - started < 5:
                # the browser handed the window to an already open copy
                print("Feche esta janela preta para sair do app.")
                await asyncio.Event().wait()
            print("Janela fechada, saindo.")
        else:
            print("Abra o endereço acima no navegador. Ctrl+C para sair.")
            await asyncio.Event().wait()
    finally:
        await agent.shutdown()
        await runner.cleanup()


def main() -> None:
    ap = argparse.ArgumentParser(description="Synko")
    ap.add_argument("--port", type=int, default=LOCAL_PORT)
    ap.add_argument("--sem-janela", dest="no_window", action="store_true",
                    help="não abrir a janela (use o navegador)")
    args = ap.parse_args()
    try:
        asyncio.run(run(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
