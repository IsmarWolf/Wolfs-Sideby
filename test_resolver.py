"""python -m unittest"""
import unittest
from unittest import mock

import resolver

QUOTA = {"error": {"type": "Exception", "message": "Quota limit exceeded", "code": 4}}
HIT = {"data": [{"title": "O Casamento", "artist": {"name": "SID"}, "album": {"title": "O Casamento", "cover_medium": "https://x/c.jpg"}}]}


class Covers(unittest.IsolatedAsyncioTestCase):
    async def lookup(self, r, answers):
        it = iter(answers)

        async def get_json(url, params=None):
            return next(it, QUOTA) if "deezer" in url else {"results": []}

        async def links(title, artist):
            return {"youtube": "https://www.youtube.com/watch?v=4-uByHaiLHk"}

        with mock.patch.object(r, "_get_json", get_json), mock.patch.object(r, "_links", links), \
                mock.patch.object(resolver.asyncio, "sleep", mock.AsyncMock()):
            return await r.from_text("O Casamento", "Sid, Spinardi & Ugo Ludovico")

    async def test_quota_is_retried(self):
        t = await self.lookup(resolver.Resolver(), [QUOTA, HIT])
        self.assertEqual(t["artwork"], "https://x/c.jpg")

    async def test_miss_uses_video_image_and_is_not_remembered(self):
        r = resolver.Resolver()
        t = await self.lookup(r, [])
        self.assertIn("ytimg.com", t["artwork"])
        t = await self.lookup(r, [HIT])
        self.assertEqual(t["artwork"], "https://x/c.jpg")


if __name__ == "__main__":
    unittest.main()
