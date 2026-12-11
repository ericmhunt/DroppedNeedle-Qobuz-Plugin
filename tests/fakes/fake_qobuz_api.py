"""Deterministic in-process fake for plugin tests; it makes no network calls."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

from qobuz_api import (
    DownloadGrant,
    DownloadNotAuthorized,
    Track,
    TrackNotFound,
)


@dataclass(frozen=True, slots=True)
class FakeTrack:
    metadata: Track
    downloads: Mapping[str, bytes]


class FakeQobuzAPI:
    """Small fake provider API with explicit, fixture-controlled download grants.

    ``downloads`` maps a quality to synthetic bytes the fake provider is
    willing to grant. This is only a test contract; it does not model Qobuz
    plans, endpoints, or real media.
    """

    def __init__(self, tracks: list[FakeTrack]) -> None:
        self._tracks = {track.metadata.id: track for track in tracks}
        self._grants: dict[str, tuple[DownloadGrant, bytes]] = {}

    def is_configured(self) -> bool:
        return True

    async def check_connection(self) -> None:
        return None

    async def search_tracks(self, query: str, *, limit: int = 50) -> list[Track]:
        terms = set(re.findall(r"[\w]+", query.casefold()))
        if not terms or limit <= 0:
            return []

        matches = []
        for track in self._tracks.values():
            metadata = f"{track.metadata.title} {track.metadata.artist} {track.metadata.album}"
            if terms.issubset(set(re.findall(r"[\w]+", metadata.casefold()))):
                matches.append(track.metadata)
        return matches[:limit]

    async def request_download(self, track_id: str, quality: str) -> DownloadGrant:
        track = self._tracks.get(track_id)
        if track is None:
            raise TrackNotFound("track not found")

        content = track.downloads.get(quality)
        if content is None and quality.startswith("flac"):
            content = track.downloads.get("flac")
        if content is None:
            raise DownloadNotAuthorized("provider did not grant this download")

        grant_id = f"fake-grant:{track_id}:{quality}"
        grant = DownloadGrant(
            grant_id=grant_id,
            track_id=track_id,
            quality=quality,
            filename=f"{track_id}.{quality}.fake-audio",
            size_bytes=len(content),
        )
        self._grants[grant_id] = (grant, content)
        return grant

    async def download(self, grant: DownloadGrant) -> bytes:
        issued = self._grants.get(grant.grant_id)
        if issued is None or issued[0] != grant:
            raise DownloadNotAuthorized("unknown or invalid download grant")
        return issued[1]


def sample_fake_qobuz_api() -> FakeQobuzAPI:
    """Return a small, wholly synthetic catalog for offline tests."""
    return FakeQobuzAPI(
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
        ]
    )
