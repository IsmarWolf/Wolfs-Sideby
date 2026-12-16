"""Reads what is playing on this PC.

On Windows it uses the system media controls (SMTC), the same source as the
volume pop-up: Spotify desktop and YouTube Music in Chrome/Edge/Firefox (or
installed as an app) both publish title, artist, album and position there.
No login and no API key are needed.

Set MJ_FAKE="Title|Artist" to fake a song when testing on another system.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import os
import sys

KNOWN_SOURCES = (
    "spotify",
    "chrome",
    "msedge",
    "firefox",
    "brave",
    "opera",
    "vivaldi",
    "music.youtube",
    "youtube",
)


def _source_name(app_id: str) -> str:
    a = (app_id or "").lower()
    if "spotify" in a:
        return "spotify"
    if "youtube" in a or "music.youtube" in a:
        return "youtube_music"
    for b in ("chrome", "msedge", "firefox", "brave", "opera", "vivaldi"):
        if b in a:
            return "browser"
    return "other"


def _secs(v) -> float | None:
    if v is None:
        return None
    if isinstance(v, dt.timedelta):
        return v.total_seconds()
    try:  # older bindings: TimeSpan with .duration in 100ns ticks
        return v.duration / 10_000_000
    except AttributeError:
        try:
            return float(v)
        except (TypeError, ValueError):
            return None


class NowPlaying:
    def __init__(self) -> None:
        self.available = False
        self.error = ""
        self._mgr = None
        self._MM = None
        self._session = None  # session picked by the last get()
        self.source = ""  # "spotify", "browser"... of that session
        self.cover: bytes | None = None  # album art of the current song
        self.cover_key: str | None = None
        self._cover_for = ""
        if os.environ.get("MJ_FAKE"):
            self.available = True
            return
        if sys.platform != "win32":
            self.error = "Detecção automática só funciona no Windows."
            return
        try:
            from winrt.windows.media.control import (  # type: ignore
                GlobalSystemMediaTransportControlsSessionManager as MM,
            )

            self._MM = MM
            self.available = True
        except Exception as e:  # pragma: no cover - Windows only
            self.error = f"Não consegui carregar o leitor de mídia do Windows ({e})."

    async def toggle(self) -> bool:
        """Play/pause the player the app is following."""
        s = self._session
        if not s:
            return False
        try:
            return bool(await s.try_toggle_play_pause_async())
        except Exception:
            return False

    async def control(self, action: str, pos: float | None = None) -> bool:
        """play / pause / seek on the player the app is following (Spotify etc.)."""
        s = self._session
        if not s:
            return False
        try:
            if action == "play":
                return bool(await s.try_play_async())
            if action == "pause":
                return bool(await s.try_pause_async())
            if action == "seek" and pos is not None:
                return bool(await s.try_change_playback_position_async(int(pos * 10_000_000)))
        except Exception:
            pass
        return False

    async def _read_cover(self, props) -> None:
        """Copy the album art Windows has for this song (Spotify and the
        browser both provide it)."""
        self.cover = self.cover_key = None
        try:
            ref = props.thumbnail
            if ref is None:
                return
            from winrt.windows.storage.streams import (  # type: ignore
                Buffer, DataReader, InputStreamOptions,
            )

            stream = await ref.open_read_async()
            size = int(stream.size)
            if not size or size > 3_000_000:
                return
            buf = Buffer(size)
            res = await stream.read_async(buf, size, InputStreamOptions.READ_AHEAD)
            reader = DataReader.from_buffer(res)
            data = bytearray(reader.unconsumed_buffer_length)
            reader.read_bytes(data)
            if data:
                self.cover = bytes(data)
                self.cover_key = hashlib.sha1(self.cover).hexdigest()[:16]
        except Exception:
            self.cover = self.cover_key = None

    async def pause_all(self) -> None:
        """Pause whatever music is playing (so an old YouTube Music tab
        doesn't keep going when the next song opens)."""
        if not self._MM:
            return
        try:
            if self._mgr is None:
                self._mgr = await self._MM.request_async()
            for s in list(self._mgr.get_sessions()):
                if int(s.get_playback_info().playback_status) == 4:
                    await s.try_pause_async()
        except Exception:
            self._mgr = None

    async def play_after_open(self, url: str) -> None:
        """Spotify often just shows a song opened by link without playing it:
        press play once the new song is loaded. Browsers autoplay on their own."""
        if not self._MM or not url.startswith(("spotify:", "https://open.spotify.com")):
            return

        async def spotify():
            mgr = await self._MM.request_async()
            for s in mgr.get_sessions():
                if "spotify" in (s.source_app_user_model_id or "").lower():
                    return s
            return None

        try:
            s = await spotify()
            before = (await s.try_get_media_properties_async()).title if s else None
            for i in range(16):
                await asyncio.sleep(0.75)
                s = s or await spotify()
                if not s:
                    continue
                title = (await s.try_get_media_properties_async()).title
                status = int(s.get_playback_info().playback_status)
                if status == 4 and title != before:
                    return
                if status != 4 and (title != before or i >= 6):
                    await s.try_play_async()
                    if title != before:
                        return
        except Exception:
            pass

    async def get(self) -> dict | None:
        fake = os.environ.get("MJ_FAKE")
        if fake:
            t, _, a = fake.partition("|")
            path = os.environ.get("MJ_FAKE_COVER")
            if path and self.cover is None:
                self.cover = open(path, "rb").read()
                self.cover_key = hashlib.sha1(self.cover).hexdigest()[:16]
            return {"title": t, "artist": a, "album": "", "source": "spotify",
                    "playing": True, "position": 42.0, "duration": 160.0, "cover": self.cover_key}
        if not self._MM:
            return None
        try:
            if self._mgr is None:
                self._mgr = await self._MM.request_async()
            sessions = list(self._mgr.get_sessions())
            current = self._mgr.get_current_session()
        except Exception as e:  # pragma: no cover
            self.error = str(e)
            self._mgr = None
            return None

        best = None
        for s in sessions:
            try:
                # no app filter: Firefox shows up as a hash id (e.g. 308046B0AF4A39CB)
                app_id = s.source_app_user_model_id or ""
                info = s.get_playback_info()
                playing = int(info.playback_status) == 4  # PLAYING
                known = any(k in app_id.lower() for k in KNOWN_SOURCES)
                rank = (4 if playing else 0) + (2 if known else 0) + (1 if current and current.source_app_user_model_id == app_id else 0)
                if best is None or rank > best[0]:
                    best = (rank, s, playing, app_id)
            except Exception:
                continue
        if not best:
            return None
        _, s, playing, app_id = best
        self._session = s
        self.source = _source_name(app_id)
        try:
            props = await s.try_get_media_properties_async()
        except Exception:
            return None
        title = (props.title or "").strip()
        if not title:
            return None
        song_key = f"{app_id}|{title}|{props.artist}"
        if song_key != self._cover_for:
            self._cover_for = song_key
            await self._read_cover(props)
        elif self.cover is None and props.thumbnail is not None:
            await self._read_cover(props)  # browsers send the art a moment later
        position = duration = None
        try:
            tl = s.get_timeline_properties()
            position = _secs(tl.position)
            end = _secs(tl.end_time)
            start = _secs(tl.start_time) or 0
            duration = (end - start) if end else None
            if playing and position is not None:
                upd = tl.last_updated_time
                if isinstance(upd, dt.datetime):
                    now = dt.datetime.now(upd.tzinfo or dt.timezone.utc)
                    position += max(0.0, (now - upd).total_seconds())
            if duration and position is not None:
                position = min(position, duration)
            if duration is not None and duration <= 0:
                duration = None
        except Exception:
            pass
        return {
            "title": title,
            "artist": (props.artist or props.album_artist or "").strip(),
            "album": (props.album_title or "").strip(),
            "source": _source_name(app_id),
            "playing": playing,
            "position": position,
            "duration": duration,
            "cover": self.cover_key,
        }
