from __future__ import annotations

import unittest

from qobuz_api import Album, DownloadNotAuthorized, Track, TrackNotFound
from tests.fakes.fake_qobuz_api import FakeAlbum, FakeQobuzAPI, FakeTrack


class FakeQobuzAPITests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.api = FakeQobuzAPI(
            [
                FakeTrack(
                    metadata=Track(
                        id="track-1",
                        title="Blue in Green",
                        artist="Miles Davis",
                        album="Kind of Blue",
                        duration_seconds=337,
                    ),
                    downloads={"flac": b"synthetic-flac-data"},
                ),
                FakeTrack(
                    metadata=Track(
                        id="track-2",
                        title="So What",
                        artist="Miles Davis",
                        album="Kind of Blue",
                    ),
                    downloads={},
                ),
            ],
            [
                FakeAlbum(
                    metadata=Album(
                        id="album:kind-of-blue",
                        title="Kind of Blue",
                        artist="Miles Davis",
                        tracks_count=2,
                        year=1959,
                    ),
                    track_ids=("track-1", "track-2"),
                )
            ],
        )

    async def test_search_matches_metadata_case_insensitively(self) -> None:
        results = await self.api.search_tracks("MILES DAVIS")

        self.assertEqual([track.id for track in results], ["track-1", "track-2"])

    async def test_search_applies_limit_and_empty_query_returns_no_results(self) -> None:
        self.assertEqual(len(await self.api.search_tracks("kind of blue", limit=1)), 1)
        self.assertEqual(await self.api.search_tracks("  "), [])

    async def test_album_search_and_lookup_return_complete_fixture_metadata(self) -> None:
        albums = await self.api.search_albums("MILES DAVIS kind of blue")
        album = await self.api.get_album("album:kind-of-blue")

        self.assertEqual([item.id for item in albums], ["album:kind-of-blue"])
        self.assertEqual(album.tracks_count, 2)
        self.assertEqual([track.id for track in album.tracks], ["track-1", "track-2"])

    async def test_download_requires_a_provider_issued_grant(self) -> None:
        grant = await self.api.request_download("track-1", "flac")

        self.assertEqual(grant.track_id, "track-1")
        self.assertEqual(grant.size_bytes, len(b"synthetic-flac-data"))
        self.assertEqual(await self.api.download(grant), b"synthetic-flac-data")

    async def test_download_is_denied_when_the_fake_provider_issues_no_grant(self) -> None:
        with self.assertRaises(DownloadNotAuthorized):
            await self.api.request_download("track-2", "flac")

    async def test_unknown_track_is_not_downloadable(self) -> None:
        with self.assertRaises(TrackNotFound):
            await self.api.request_download("missing-track", "flac")

    async def test_download_rejects_a_forged_grant(self) -> None:
        forged = await self.api.request_download("track-1", "flac")
        forged = type(forged)(
            grant_id=forged.grant_id,
            track_id="track-2",
            quality=forged.quality,
            filename=forged.filename,
            size_bytes=forged.size_bytes,
        )

        with self.assertRaises(DownloadNotAuthorized):
            await self.api.download(forged)


if __name__ == "__main__":
    unittest.main()
