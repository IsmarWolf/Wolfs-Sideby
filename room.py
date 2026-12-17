"""The shared room: who is in it, what each one is listening to, the queue
and the song playing for everyone. Runs on the host's PC; friends connect
with a WebSocket (from the app or from any browser)."""
from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import json
import secrets
import time
import urllib.parse as up
from collections import OrderedDict
from pathlib import Path

from aiohttp import WSMsgType, web

from resolver import Resolver, norm, same_song

WEB_DIR = Path(__file__).parent / "web"
MAX_HISTORY = 30
MAX_QUEUE = 200
MAX_COVERS = 200
MAX_COVER_BYTES = 600_000
IMG_HOSTS = (
    "mzstatic.com", "dzcdn.net", "deezer.com", "scdn.co", "spotifycdn.com",
    "ytimg.com", "ggpht.com", "googleusercontent.com", "sndcdn.com",
)
_img_cache: "OrderedDict[str, tuple[str, bytes]]" = OrderedDict()


def make_img_proxy(resolver: Resolver):
    """Serves album art from the music services through this server, so the
    window can read its colours (the background follows the cover)."""

    async def handler(request: web.Request) -> web.Response:
        u = request.query.get("u", "")
        p = up.urlparse(u)
        host = (p.hostname or "").lower()
        if p.scheme != "https" or not any(host == h or host.endswith("." + h) for h in IMG_HOSTS):
            raise web.HTTPForbidden()
        hit = _img_cache.get(u)
        if not hit:
            try:
                s = await resolver._http()
                async with s.get(u, allow_redirects=False) as r:
                    ctype = r.headers.get("Content-Type", "").split(";")[0]
                    if r.status != 200 or not ctype.startswith("image/"):
                        raise web.HTTPNotFound()
                    data = b""  # read(n) returns only what has arrived so far: loop to the end
                    while len(data) < 2_500_000 and (chunk := await r.content.read(65536)):
                        data += chunk
            except web.HTTPException:
                raise
            except Exception:
                raise web.HTTPNotFound()
            hit = (ctype, data)
            _img_cache[u] = hit
            while len(_img_cache) > 300:
                _img_cache.popitem(last=False)
        return web.Response(body=hit[1], content_type=hit[0], headers={
            "Access-Control-Allow-Origin": "*", "Cache-Control": "max-age=86400"})

    return handler


def sniff_image(data: bytes) -> str | None:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:3] == b"GIF":
        return "image/gif"
    if data[4:12] in (b"ftypavif", b"ftypheic"):
        return "image/avif"
    return None


async def _with_cover(coro, cover_key: str | None):
    """Use the art from the sharer's PC when the catalog doesn't have the song."""
    track = await coro
    if track:
        track = dict(track)
        if cover_key and not (track.get("found") and track.get("artwork")):
            track["artwork"] = "cover:" + cover_key
    return track


def new_code() -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(secrets.choice(alphabet) for _ in range(5))


class Member:
    def __init__(self, ws: web.WebSocketResponse, name: str, kind: str) -> None:
        self.id = "m" + secrets.token_hex(4)
        self.ws = ws
        self.name = name
        self.kind = kind  # "app" or "web"
        self.listening: dict | None = None  # raw now-playing from their PC
        self.track: dict | None = None  # resolved version (with links)
        self.joined = time.time()
        self.host = False  # the room's creator, on this PC

    def public(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "kind": self.kind,
            "host": self.host,
            "listening": self.listening,
            "track": self.track,
        }


class Room:
    def __init__(self, resolver: Resolver, code: str | None = None) -> None:
        self.resolver = resolver
        self.code = code or new_code()
        self.members: dict[str, Member] = {}
        self.queue: list[dict] = []
        self.current: dict | None = None
        self.history: list[dict] = []
        self.roundrobin = True
        self.last_turn: str | None = None
        self._seq = 0
        self._timer: asyncio.Task | None = None
        self._bg: set[asyncio.Task] = set()
        self._announce: dict[str, str] = {}  # item id -> who added it, toasted once its name is known
        self.covers: "OrderedDict[str, tuple[str, bytes]]" = OrderedDict()

    # ---------- helpers ----------
    def _spawn(self, coro) -> None:
        t = asyncio.create_task(coro)
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)

    def _new_item(self, by: Member | None, track: dict | None, label: str) -> dict:
        self._seq += 1
        return {
            "id": f"i{self._seq}",
            "by": by.id if by else None,
            "by_name": by.name if by else "?",
            "label": label,
            "track": track,
            "status": "ok" if track else "resolving",
            "added_at": time.time(),
        }

    def ordered_queue(self) -> list[dict]:
        """Queue in play order. In round-robin mode, songs alternate between
        people (one from each), starting after whoever played last."""
        if not self.roundrobin:
            return list(self.queue)
        groups: dict[str, list[dict]] = {}
        order: list[str] = []
        for it in self.queue:
            k = it["by"] or "?"
            if k not in groups:
                groups[k] = []
                order.append(k)
            groups[k].append(it)
        if self.last_turn in order and len(order) > 1:
            i = order.index(self.last_turn)
            order = order[i + 1 :] + order[: i + 1]
        out: list[dict] = []
        while any(groups.values()):
            for k in order:
                if groups[k]:
                    out.append(groups[k].pop(0))
        return out

    def state_for(self, member: Member) -> dict:
        return {
            "type": "state",
            "you": member.id,
            "room": {
                "code": self.code,
                "roundrobin": self.roundrobin,
                "members": [m.public() for m in self.members.values()],
                "queue": self.ordered_queue(),
                "current": self.current,
                "history": self.history[-MAX_HISTORY:][::-1],
                "server_time": time.time(),
            },
        }

    async def broadcast(self) -> None:
        for m in list(self.members.values()):
            await self._send(m, self.state_for(m))

    async def toast(self, text: str, only: Member | None = None) -> None:
        targets = [only] if only else list(self.members.values())
        for m in targets:
            await self._send(m, {"type": "toast", "text": text})

    async def _send(self, m: Member, payload: dict) -> None:
        try:
            if not m.ws.closed:
                await m.ws.send_str(json.dumps(payload))
        except Exception:
            pass

    def _duplicate(self, track: dict | None, label: str) -> bool:
        items = list(self.queue) + ([self.current] if self.current else [])
        for it in items:
            if track and it.get("track") and same_song(track, it["track"]):
                return True
            if not track and norm(it.get("label")) == norm(label):
                return True
        return False

    # ---------- playback ----------
    async def _start(self, item: dict | None) -> None:
        if self.current:
            self.current["ended_at"] = time.time()
            self.history.append(self.current)
            self.history = self.history[-MAX_HISTORY:]
        self.current = None
        if item:
            item = dict(item)
            item["started_at"] = time.time()
            item["paused"] = False
            item["paused_pos"] = 0.0
            self.current = item
            self.last_turn = item.get("by")
        self._arm_timer()
        await self.broadcast()

    def _arm_timer(self) -> None:
        """Fallback auto-advance when nobody's player reports the end."""
        if self._timer:
            self._timer.cancel()
            self._timer = None
        cur = self.current
        dur = (cur or {}).get("track", {}) or {}
        dur = dur.get("duration") if isinstance(dur, dict) else None
        if cur and dur and not cur.get("paused"):
            cid = cur["id"]
            left = float(dur) - self.position()

            async def later() -> None:
                await asyncio.sleep(max(0.0, left) + 25)
                if self.current and self.current["id"] == cid:
                    await self.advance()

            self._timer = asyncio.create_task(later())

    def position(self) -> float:
        """Where the room's song is now: every player syncs to this."""
        cur = self.current
        if not cur:
            return 0.0
        if cur.get("paused"):
            return cur.get("paused_pos", 0.0)
        return time.time() - cur.get("started_at", time.time())

    async def advance(self) -> None:
        nxt = self.ordered_queue()
        if nxt:
            item = nxt[0]
            self.queue = [i for i in self.queue if i["id"] != item["id"]]
            await self._start(item)
        else:
            await self._start(None)

    async def _resolve_item(self, item: dict, how) -> None:
        try:
            track = await how
        except Exception:
            track = None
        item["track"] = track
        item["status"] = ("ok" if track.get("found") else "search") if track else "failed"
        if track:
            item["label"] = f'{track["title"]} - {track["artist"]}'.strip(" -")
        if self.current and self.current["id"] == item["id"]:
            self.current.update(track=track, status=item["status"], label=item["label"])
            self._arm_timer()
        await self.broadcast()
        who = self._announce.pop(item["id"], None)
        if who:
            await self.toast(f"{who} adicionou: {item['label']}")

    async def _add_playlist(self, m: Member, url: str) -> None:
        room_left = MAX_QUEUE - len(self.queue)
        await self.toast("Lendo a playlist...", m)
        songs = await self.resolver.from_playlist(url, min(room_left, 100))
        if not songs:
            await self.toast("Não deu para ler essa playlist (ela precisa ser pública).", m)
            return
        added = 0
        gate = asyncio.Semaphore(4)  # don't fire 100 searches at once

        async def one(query):
            async with gate:
                return await self.resolver.from_query(query)

        for label, query in songs:
            if self._duplicate(None, label):
                continue
            item = self._new_item(m, None, label)
            self.queue.append(item)
            added += 1
            if not self.current:
                self.queue.remove(item)
                await self._start(item)
                item = self.current
            self._spawn(self._resolve_item(item, one(query)))
        await self.broadcast()
        await self.toast(f"{m.name} adicionou {added} músicas de uma playlist.")

    async def _resolve_member(self, m: Member) -> None:
        lst = m.listening
        if not lst or not lst.get("title"):
            m.track = None
            await self.broadcast()
            return
        try:
            tr = await _with_cover(
                self.resolver.from_text(lst["title"], lst.get("artist", ""), lst.get("album", "")),
                lst.get("cover"))
        except Exception:
            tr = None
        # still the same song? (the dict may have been replaced to add a cover)
        now = m.listening
        if now and now.get("title") == lst.get("title") and now.get("artist") == lst.get("artist"):
            if tr and now.get("cover") and not (tr.get("found") and tr.get("artwork")):
                tr = dict(tr, artwork="cover:" + now["cover"])
            m.track = tr
            await self.broadcast()

    # ---------- messages ----------
    async def handle(self, m: Member, msg: dict) -> None:
        t = msg.get("type")
        if t == "listening":
            lst = msg.get("track") or None
            if lst and not lst.get("title"):
                lst = None
            prev = m.listening
            changed = (
                (prev or {}).get("title") != (lst or {}).get("title")
                or (prev or {}).get("artist") != (lst or {}).get("artist")
                or (prev or {}).get("cover") != (lst or {}).get("cover")
            )
            if lst:
                lst = {k: lst.get(k) for k in ("title", "artist", "album", "source", "playing", "cover")}
                if lst["cover"] not in self.covers:
                    lst["cover"] = None
            m.listening = lst
            if changed:
                m.track = None
                self._spawn(self._resolve_member(m))
            await self.broadcast()

        elif t == "add":
            if len(self.queue) >= MAX_QUEUE:
                await self.toast("A fila está cheia.", m)
                return
            if msg.get("member"):
                src = self.members.get(msg["member"])
                if not src or not src.listening:
                    await self.toast("Essa pessoa não está ouvindo nada agora.", m)
                    return
                lst = src.listening
                label = f'{lst["title"]} - {lst.get("artist", "")}'.strip(" -")
                if self._duplicate(src.track or lst, label):
                    await self.toast("Essa música já está na fila.", m)
                    return
                item = self._new_item(m, None, label)
                coro = _with_cover(
                    _value(src.track)
                    if src.track
                    else self.resolver.from_text(lst["title"], lst.get("artist", ""), lst.get("album", "")),
                    lst.get("cover"),
                )
            else:
                text = str(msg.get("text") or "").strip()[:300]
                if not text:
                    return
                if self.resolver.playlist_url(text):
                    await self._add_playlist(m, text)
                    return
                if self._duplicate(None, text):
                    await self.toast("Essa música já está na fila.", m)
                    return
                item = self._new_item(m, None, text)
                coro = self.resolver.from_query(text)
            self.queue.append(item)
            if not self.current:
                self.queue.remove(item)
                await self._start(item)
                cur = self.current
                self._spawn(self._resolve_item(cur, coro))
            else:
                await self.broadcast()
                self._spawn(self._resolve_item(item, coro))
            if msg.get("auto"):
                return
            if item.get("status") == "resolving":
                self._announce[item["id"]] = m.name  # a pasted link: say the song's name once it is known
            else:
                await self.toast(f"{m.name} adicionou: {item['label']}")

        elif t == "remove":
            self.queue = [i for i in self.queue if i["id"] != msg.get("id")]
            await self.broadcast()

        elif t == "move" and not self.roundrobin:
            ids = [i["id"] for i in self.queue]
            if msg.get("id") in ids:
                i = ids.index(msg["id"])
                j = i + (1 if msg.get("dir", 1) > 0 else -1)
                if 0 <= j < len(self.queue):
                    self.queue[i], self.queue[j] = self.queue[j], self.queue[i]
            await self.broadcast()

        elif t == "play":
            item = next((i for i in self.queue if i["id"] == msg.get("id")), None)
            if item:
                self.queue.remove(item)
                await self._start(item)
                await self.toast(f"{m.name} colocou para tocar: {item['label']}")

        elif t == "skip":
            if self.current:
                await self.toast(f"{m.name} pulou a música.")
            await self.advance()

        elif t == "cover":
            try:
                data = base64.b64decode(str(msg.get("data") or ""), validate=True)
            except (binascii.Error, ValueError):
                return
            ctype = sniff_image(data)
            if not ctype or len(data) > MAX_COVER_BYTES:
                return
            key = hashlib.sha1(data).hexdigest()[:16]
            self.covers[key] = (ctype, data)
            while len(self.covers) > MAX_COVERS:
                self.covers.popitem(last=False)
            if m.listening is not None and msg.get("key") == key and m.listening.get("cover") != key:
                m.listening = dict(m.listening, cover=key)
                if m.track and not (m.track.get("found") and m.track.get("artwork")):
                    m.track = dict(m.track, artwork="cover:" + key)
                await self.broadcast()

        elif t == "back":
            if self.history:
                prev = self.history.pop()
                if self.current:
                    cur = {k: v for k, v in self.current.items() if k not in ("started_at", "ended_at")}
                    self.queue.insert(0, cur)
                    self.current = None
                prev = {k: v for k, v in prev.items() if k != "ended_at"}
                await self._start(prev)
                await self.toast(f"{m.name} voltou para: {prev['label']}")

        elif t in ("pause", "resume", "seek") and self.current:
            cur = self.current
            pos = self.position()
            if t == "seek":
                try:
                    pos = max(0.0, float(msg.get("pos")))
                except (TypeError, ValueError):
                    return
            elif t == "pause":
                cur["paused"] = True
            else:
                cur["paused"] = False
            cur["paused_pos"] = pos
            cur["started_at"] = time.time() - pos
            self._arm_timer()
            await self.broadcast()

        elif t == "ended":
            if self.current and self.current["id"] == msg.get("id"):
                await self.advance()

        elif t == "replay":
            old = next((h for h in self.history if h["id"] == msg.get("id")), None)
            if old:
                item = self._new_item(m, old.get("track"), old["label"])
                item["status"] = old.get("status", "ok")
                self.queue.append(item)
                await self.broadcast()
                await self.toast(f"{m.name} adicionou de novo: {item['label']}")

        elif t == "roundrobin":
            self.roundrobin = bool(msg.get("on"))
            if not self.roundrobin:
                self.queue = self.ordered_queue_with(True)
            await self.broadcast()

        elif t == "kick" and m.host:
            out = self.members.get(msg.get("id"))
            if out and out is not m:
                await self._send(out, {"type": "closed", "text": "Você foi removido da sala."})
                await out.ws.close()
                await self.toast(f"{m.name} removeu {out.name} da sala.")

        elif t == "rename":
            name = str(msg.get("name") or "").strip()[:30]
            if name:
                m.name = name
                await self.broadcast()

    def ordered_queue_with(self, rr: bool) -> list[dict]:
        keep = self.roundrobin
        self.roundrobin = rr
        try:
            return self.ordered_queue()
        finally:
            self.roundrobin = keep

    # ---------- aiohttp ----------
    async def ws_handler(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=20, compress=False)
        await ws.prepare(request)
        member: Member | None = None
        try:
            async for raw in ws:
                if raw.type != WSMsgType.TEXT:
                    continue
                try:
                    msg = json.loads(raw.data)
                except ValueError:
                    continue
                if member is None:
                    if msg.get("type") != "hello":
                        continue
                    if str(msg.get("code", "")).strip().upper() != self.code:
                        await ws.send_str(json.dumps({"type": "error", "text": "Código da sala errado."}))
                        await ws.close()
                        break
                    name = str(msg.get("name") or "Alguém").strip()[:30] or "Alguém"
                    member = Member(ws, name, "app" if msg.get("kind") == "app" else "web")
                    # cloudflared also connects from 127.0.0.1, but adds Cf-Connecting-Ip
                    member.host = (request.remote in ("127.0.0.1", "::1")
                                   and "Cf-Connecting-Ip" not in request.headers and member.kind == "app")
                    self.members[member.id] = member
                    await self.broadcast()
                    await self.toast(f"{name} entrou na sala.")
                    continue
                await self.handle(member, msg)
        finally:
            if member:
                self.members.pop(member.id, None)
                await self.broadcast()
                await self.toast(f"{member.name} saiu da sala.")
        return ws

    async def close(self) -> None:
        """Tell everyone the room is closing, then drop the connections."""
        if self._timer:
            self._timer.cancel()
        for m in list(self.members.values()):
            await self._send(m, {"type": "closed", "text": "A sala foi fechada por quem hospedava."})
            try:
                await m.ws.close()
            except Exception:
                pass
        self.members.clear()

    async def index(self, request: web.Request) -> web.Response:
        return web.FileResponse(WEB_DIR / "index.html")

    async def cover(self, request: web.Request) -> web.Response:
        hit = self.covers.get(request.match_info["key"])
        if not hit:
            raise web.HTTPNotFound()
        return web.Response(body=hit[1], content_type=hit[0], headers={
            "Access-Control-Allow-Origin": "*", "Cache-Control": "max-age=86400"})

    def make_app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/", self.index)
        app.router.add_get("/icon.png", lambda r: web.FileResponse(WEB_DIR / "icon.png"))
        app.router.add_get("/ws/room", self.ws_handler)
        app.router.add_get("/cover/{key}", self.cover)
        app.router.add_get("/img", make_img_proxy(self.resolver))
        app.router.add_get("/ping", _ping)
        return app


async def _ping(request: web.Request) -> web.Response:
    return web.json_response({"ok": True, "app": "sideby"})


async def _value(v):
    return v
