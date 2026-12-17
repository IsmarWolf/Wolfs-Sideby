"""Turns "title + artist" or a pasted link into links for every service.

Chain: iTunes Search / Deezer search (free, no key) find the exact track,
then a YouTube search (and the Spotify API, if configured) find the same song there. If nothing matches, search links are
used so the song can still be opened on any service.
"""
from __future__ import annotations

import asyncio
import difflib
import json
import re
import time
import unicodedata
import urllib.parse as up

import aiohttp

BROWSER_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
COUNTRY = "BR"
MIN_SCORE = 0.72

_NOISE = re.compile(
    r"\b(official|music|video|audio|lyric|lyrics|visualizer|clipe|oficial|videoclipe|"
    r"remaster(ed)?|ao vivo|live|hd|hq|4k)\b"
)


def norm(text: str | None) -> str:
    """Lowercase, no accents, no brackets/feat/noise words."""
    s = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    s = re.sub(r"\(.*?\)|\[.*?\]", " ", s)
    s = re.sub(r"\b(feat|ft|featuring|part|prod)\b\.?.*", " ", s)
    s = _NOISE.sub(" ", s)
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(s.split())


def clean_artist(artist: str | None) -> str:
    a = (artist or "").strip()
    a = re.sub(r"\s*-\s*Topic$", "", a, flags=re.I)
    a = re.sub(r"VEVO$", "", a)
    return a.strip()


def similar(a: str | None, b: str | None) -> float:
    na, nb = norm(a), norm(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    return difflib.SequenceMatcher(None, na, nb).ratio()


def artist_match(found: str | None, wanted: str | None) -> float:
    if not wanted:
        return 0.8
    nf, nw = norm(found), norm(wanted)
    if not nf:
        return 0.0
    if nf in nw or nw in nf:
        return 1.0
    # "A, B" vs "A e B": any shared artist counts
    parts_f = {p.strip() for p in re.split(r",|&| e | and | x ", nf) if p.strip()}
    parts_w = {p.strip() for p in re.split(r",|&| e | and | x ", nw) if p.strip()}
    if parts_f & parts_w:
        return 0.95
    return similar(found, wanted)


def same_song(a: dict | None, b: dict | None) -> bool:
    """Loose check that two tracks are the same song."""
    if not a or not b:
        return False
    if similar(a.get("title"), b.get("title")) < 0.8:
        return False
    if a.get("artist") and b.get("artist"):
        return artist_match(a.get("artist"), b.get("artist")) >= 0.6
    return True


def search_links(title: str, artist: str) -> dict:
    q = f"{title} {artist}".strip()
    return {
        "spotify": "https://open.spotify.com/search/" + up.quote(q),
        "youtube_music": "https://music.youtube.com/search?q=" + up.quote_plus(q),
    }


_COMPILATION = re.compile(r"soundtrack|trilha sonora|colonna sonora|banda sonora|\bost\b|original motion picture|"
                          r"\bhits\b|greatest|best of|o melhor d|compilation|cole[cç][aã]o|ao vivo|live at", re.I)
_YT_NOISE = re.compile(r"\s*[\(\[][^\)\]]*(official|video|audio|lyric|visualizer|clipe|oficial|hd|4k)[^\)\]]*[\)\]]", re.I)


def yt_thumb(url: str | None) -> str | None:
    m = re.search(r"[?&]v=([\w-]{6,})", url or "")
    return f"https://i.ytimg.com/vi/{m.group(1)}/hqdefault.jpg" if m else None


LINK_RE = re.compile(r"https?://\S+", re.I)


def clean_url(url: str) -> str:
    url = url.strip().strip("<>\"'")
    p = up.urlparse(url)
    host = p.netloc.lower()
    if "youtube.com" in host or "youtu.be" in host:
        qs = up.parse_qs(p.query)
        if "youtu.be" in host:
            vid = p.path.strip("/")
            return f"https://music.youtube.com/watch?v={vid}"
        if "v" in qs:
            base = "music.youtube.com" if host.startswith("music.") else "www.youtube.com"
            return f"https://{base}/watch?v={qs['v'][0]}"
    if "spotify.com" in host:
        path = re.sub(r"^/intl-[a-z]{2}(-[a-z]{2})?", "", p.path)
        return f"https://open.spotify.com{path}"
    return url


class Resolver:
    def __init__(self) -> None:
        self._session: aiohttp.ClientSession | None = None
        self._cache: dict[str, tuple[float, object]] = {}
        self.spotify_id = self.spotify_secret = ""
        self._sp_token, self._sp_exp = "", 0.0

    async def _http(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=12),
                headers={"User-Agent": "Sideby/1.0"},
            )
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    async def _get_json(self, url: str, params: dict | None = None):
        try:
            s = await self._http()
            async with s.get(url, params=params) as r:
                if r.status != 200:
                    return r.status
                return await r.json(content_type=None)
        except Exception:
            return None

    def _cached(self, key: str, ttl: float = 6 * 3600):
        hit = self._cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return True, hit[1]
        return False, None

    def _store(self, key: str, value) -> None:
        if len(self._cache) > 2000:
            self._cache.clear()
        self._cache[key] = (time.time(), value)

    # ---------- direct links ----------
    # song.link's free API was shut down (401 PUBLIC_API_ACCESS_DEPRECATED), so links are found directly.
    async def _get_text(self, url: str, params: dict) -> str:
        try:
            s = await self._http()
            async with s.get(url, params=params, headers={"User-Agent": BROWSER_UA, "Accept-Language": "pt-BR,pt;q=0.9"}) as r:
                return await r.text() if r.status == 200 else ""
        except Exception:
            return ""

    async def _youtube_id(self, title: str, artist: str) -> str | None:
        html = await self._get_text("https://www.youtube.com/results",
                                    {"search_query": f"{artist} {title} audio".strip()})
        # the first "videoId" on the page is often an ad or a shelf: take the first
        # real result whose title has the song's name in it
        hits = re.findall(r'"videoRenderer":\{"videoId":"([A-Za-z0-9_-]{11})".{0,4000}?"title":\{"runs":\[\{"text":"((?:[^"\\]|\\.)*)"',
                          html or "")[:10]
        want = norm(title)
        for vid, text in hits:
            if want and (want in norm(text) or similar(text, title) >= 0.6):
                return vid
        return hits[0][0] if hits else None

    async def _spotify_id(self, title: str, artist: str) -> str | None:
        """Needs a free Spotify developer app (spotify_client_id/secret in config.json);
        without it Spotify users get the search page."""
        if not (self.spotify_id and self.spotify_secret):
            return None
        try:
            s = await self._http()
            if time.time() > self._sp_exp:
                async with s.post("https://accounts.spotify.com/api/token", data={"grant_type": "client_credentials"},
                                  auth=aiohttp.BasicAuth(self.spotify_id, self.spotify_secret)) as r:
                    tok = await r.json(content_type=None)
                self._sp_token = tok["access_token"]
                self._sp_exp = time.time() + int(tok.get("expires_in", 3600)) - 60
            q = f"track:{title} artist:{artist}" if artist else title
            async with s.get("https://api.spotify.com/v1/search", params={"q": q, "type": "track", "limit": 5, "market": COUNTRY},
                             headers={"Authorization": "Bearer " + self._sp_token}) as r:
                items = ((await r.json(content_type=None)).get("tracks") or {}).get("items") or []
        except Exception:
            return None
        for it in items:
            if similar(it.get("name"), title) >= 0.6:
                return it.get("id")
        return None

    async def _links(self, title: str, artist: str) -> dict:
        key = "lk:" + norm(title) + "|" + norm(artist)
        ok, val = self._cached(key)
        if ok:
            return dict(val)
        yt, sp = await asyncio.gather(self._youtube_id(title, artist), self._spotify_id(title, artist))
        links: dict = {}
        if yt:
            links["youtube_music"] = f"https://music.youtube.com/watch?v={yt}"
            links["youtube"] = f"https://www.youtube.com/watch?v={yt}"
        if sp:
            links["spotify"] = f"https://open.spotify.com/track/{sp}"
            links["spotify_uri"] = f"spotify:track:{sp}"
        if links:
            self._store(key, links)
        return links

    # ---------- catalog search ----------
    @staticmethod
    def _score(c: dict, title: str, artist: str) -> float:
        s = 0.65 * similar(c["title"], title) + 0.35 * artist_match(c["artist"], artist)
        # a soundtrack/compilation copy of the song has the wrong cover: prefer the artist's own album
        if c.get("compilation") or _COMPILATION.search(c.get("album") or ""):
            s -= 0.1
        # "(Remix)", "(Ao Vivo)"... that the query didn't ask for: another version of the song
        if re.search(r"[\(\[]", c["title"]) and not re.search(r"[\(\[]", title):
            s -= 0.05
        return s

    async def _itunes(self, title: str, artist: str):
        data = await self._get_json(
            "https://itunes.apple.com/search",
            {"term": f"{title} {artist}".strip(), "entity": "song", "limit": 10, "country": COUNTRY},
        )
        if not isinstance(data, dict):
            return None
        best = None
        for r in data.get("results") or []:
            c = {
                "title": r.get("trackName") or "",
                "artist": r.get("artistName") or "",
                "album": r.get("collectionName") or "",
                "artwork": (r.get("artworkUrl100") or "").replace("100x100", "300x300") or None,
                "duration": (r.get("trackTimeMillis") or 0) / 1000 or None,
                "url": r.get("trackViewUrl"),
                "compilation": (r.get("collectionArtistName") or "").lower() in ("various artists", "vários artistas"),
            }
            c["score"] = self._score(c, title, artist)
            if not best or c["score"] > best["score"]:
                best = c
        return best

    async def _deezer(self, title: str, artist: str):
        queries = []
        if artist:
            queries.append(f'track:"{title}" artist:"{artist}"')
        queries.append(f"{title} {artist}".strip())
        best = None
        for q in queries:
            for wait in (2, 3, 0):  # over 50 searches in 5 s (a playlist) Deezer answers 200 with an "error"
                data = await self._get_json("https://api.deezer.com/search", {"q": q, "limit": 10})
                if isinstance(data, dict) and "error" not in data:
                    break
                await asyncio.sleep(wait)
            if not isinstance(data, dict):
                continue
            for r in data.get("data") or []:
                c = {
                    "title": r.get("title") or "",
                    "artist": (r.get("artist") or {}).get("name") or "",
                    "album": (r.get("album") or {}).get("title") or "",
                    "artwork": (r.get("album") or {}).get("cover_medium"),
                    "duration": r.get("duration") or None,
                    "url": r.get("link"),
                }
                c["score"] = self._score(c, title, artist)
                if not best or c["score"] > best["score"]:
                    best = c
            if best and best["score"] >= MIN_SCORE:
                break
        return best

    async def _find(self, title: str, artist: str):
        found = await asyncio.gather(self._itunes(title, artist), self._deezer(title, artist), return_exceptions=True)
        found = [c for c in found if isinstance(c, dict)]
        best = max(found, key=lambda c: c["score"], default=None)
        return best if best and best["score"] >= MIN_SCORE else None

    # ---------- public ----------
    async def from_text(self, title: str, artist: str = "", album: str = "") -> dict:
        title = (title or "").strip()
        artist = clean_artist(artist)
        key = "tx:" + norm(title) + "|" + norm(artist)
        ok, val = self._cached(key)
        if ok:
            return dict(val)
        track = {
            "title": title,
            "artist": artist,
            "album": album or "",
            "artwork": None,
            "duration": None,
            "links": {},
            "search": search_links(title, artist),
            "found": False,
        }
        best = await self._find(title, artist)
        if best:
            track.update(
                title=best["title"] or title,
                artist=best["artist"] or artist,
                album=best["album"] or album,
                artwork=best["artwork"],
                duration=best["duration"],
                found=True,
            )
        track["links"] = await self._links(track["title"], track["artist"])
        if best and best.get("url"):
            track["links"]["deezer" if "deezer" in best["url"] else "apple"] = best["url"]
        if not track["artwork"]:
            track["artwork"] = yt_thumb(track["links"].get("youtube"))
        if best:  # a miss may be a catalog that was down: look again next time
            self._store(key, track)
        return dict(track)

    async def from_link(self, url: str) -> dict | None:
        url = clean_url(url)
        key = "ln:" + url
        ok, val = self._cached(key)
        if ok:
            return dict(val) if val else None
        track = None
        title, artist = await self._oembed(url)
        title = _YT_NOISE.sub("", title).strip()
        if title:
            track = await self.from_text(title, artist)
        if not track and re.search(r"spotify\.com/track/|youtube\.com/watch|youtu\.be/", url):
            name = "Link do Spotify" if "spotify" in url else "Link do YouTube"
            track = {"title": name, "artist": "", "album": "", "artwork": None, "duration": None,
                     "links": {}, "search": {}, "found": False}
        if track:
            host = up.urlparse(url).netloc
            if "spotify.com" in host and "/track/" in url:
                track["links"].setdefault("spotify", url)
                track["links"].setdefault("spotify_uri", "spotify:track:" + url.rstrip("/").split("/")[-1])
            elif "music.youtube.com" in host:
                track["links"]["youtube_music"] = url  # the exact video pasted, not a search match
            elif "youtube.com" in host:
                track["links"]["youtube"] = url
            if not track["found"]:  # the pasted video's own image, not a search match's
                track["artwork"] = yt_thumb(url) or track.get("artwork")
            if track["found"]:
                self._store(key, track)
        return dict(track) if track else None

    async def _oembed(self, url: str) -> tuple[str, str]:
        host = up.urlparse(url).netloc
        if "spotify.com" in host:
            data = await self._get_json("https://open.spotify.com/oembed", {"url": url})
            if isinstance(data, dict):
                return data.get("title") or "", ""
        if "youtube.com" in host:
            yt = url.replace("music.youtube.com", "www.youtube.com")
            data = await self._get_json("https://www.youtube.com/oembed", {"url": yt, "format": "json"})
            if isinstance(data, dict):
                title = data.get("title") or ""
                author = clean_artist(data.get("author_name"))
                if " - " in title and not author.endswith("Topic"):
                    a, t = title.split(" - ", 1)
                    return t, a
                return title, author
        return "", ""

    # ---------- playlists ----------
    @staticmethod
    def playlist_url(text: str) -> str | None:
        m = LINK_RE.search(text or "")
        url = m.group(0) if m else ""
        if re.search(r"youtube\.com/playlist\?", url) or re.search(r"spotify\.com/(intl-[\w-]+/)?(playlist|album)/", url):
            return url
        return None

    async def from_playlist(self, url: str, limit: int) -> list[tuple[str, str]]:
        """Songs of a YouTube/YT Music playlist or a Spotify playlist/album, as (label, query) pairs:
        query is the exact video link for YouTube, 'title - artist' for Spotify."""
        out: list[tuple[str, str]] = []
        if "youtube.com" in url:
            lst = up.parse_qs(up.urlparse(url).query).get("list", [""])[0]
            html = await self._get_text("https://www.youtube.com/playlist", {"list": lst})
            m = re.search(r"var ytInitialData = (\{.*?\});</script>", html)
            if not m:
                return out

            def walk(o):
                if isinstance(o, dict):
                    v = o.get("lockupViewModel") or o.get("playlistVideoRenderer")
                    if isinstance(v, dict):
                        vid = v.get("contentId") or v.get("videoId")
                        t = (v.get("metadata", {}).get("lockupMetadataViewModel", {}).get("title", {}).get("content")
                             or "".join(r.get("text", "") for r in v.get("title", {}).get("runs", [])))
                        if vid and t and len(out) < limit:
                            out.append((_YT_NOISE.sub("", t).strip(), f"https://music.youtube.com/watch?v={vid}"))
                        return
                    for x in o.values():
                        walk(x)
                elif isinstance(o, list):
                    for x in o:
                        walk(x)

            walk(json.loads(m.group(1)))
        else:
            kind, sid = re.search(r"/(playlist|album)/([\w]+)", url).groups()
            html = await self._get_text(f"https://open.spotify.com/embed/{kind}/{sid}", {})
            m = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html)
            if not m:
                return out

            def tracks(o):
                if isinstance(o, dict):
                    if isinstance(o.get("trackList"), list):
                        return o["trackList"]
                    for x in o.values():
                        r = tracks(x)
                        if r:
                            return r
                elif isinstance(o, list):
                    for x in o:
                        r = tracks(x)
                        if r:
                            return r
                return None

            for t in (tracks(json.loads(m.group(1))) or [])[:limit]:
                label = f'{t.get("title", "")} - {t.get("subtitle", "")}'.replace("\xa0", " ").strip(" -")
                if label:
                    out.append((label, label))
        return out

    async def from_query(self, text: str) -> dict | None:
        """Text typed in the 'add' box: a link, 'song - artist' or just a name."""
        text = (text or "").strip()
        m = LINK_RE.search(text)
        if m:
            return await self.from_link(m.group(0))
        for sep in (" - ", " – ", " — "):
            if sep in text:
                left, right = (x.strip() for x in text.split(sep, 1))
                first = await self.from_text(left, right)
                if first["found"]:
                    return first
                second = await self.from_text(right, left)
                return second if second["found"] else first
        return await self.from_text(text, "")
