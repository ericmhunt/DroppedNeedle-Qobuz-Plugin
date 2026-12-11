"""Deterministic in-process fake for plugin tests; it makes no network calls."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

from qobuz_api import (
    Album,
    AlbumNotFound,
    DownloadGrant,
    DownloadNotAuthorized,
    Track,
    TrackNotFound,
)


@dataclass(frozen=True, slots=True)
class FakeTrack:
    metadata: Track
    downloads: Mapping[str, bytes]


@dataclass(frozen=True, slots=True)
class FakeAlbum:
    metadata: Album
    track_ids: tuple[str, ...]


class FakeQobuzAPI:
    """Small fake provider API with explicit, fixture-controlled download grants.

    ``downloads`` maps a quality to synthetic bytes the fake provider is
    willing to grant. This is only a test contract; it does not model Qobuz
    plans, endpoints, or real media.
    """

    def __init__(self, tracks: list[FakeTrack], albums: list[FakeAlbum] | None = None) -> None:
        self._tracks = {track.metadata.id: track for track in tracks}
        self._albums = {album.metadata.id: album for album in albums or []}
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

    async def search_albums(self, query: str, *, limit: int = 50) -> list[Album]:
        terms = set(re.findall(r"[\w]+", query.casefold()))
        if not terms or limit <= 0:
            return []
        matches = []
        for album in self._albums.values():
            metadata = f"{album.metadata.title} {album.metadata.artist}"
            if terms.issubset(set(re.findall(r"[\w]+", metadata.casefold()))):
                matches.append(album.metadata)
        return matches[:limit]

    async def get_album(self, album_id: str) -> Album:
        album = self._albums.get(album_id)
        if album is None:
            raise AlbumNotFound("album not found")
        try:
            tracks = tuple(self._tracks[track_id].metadata for track_id in album.track_ids)
        except KeyError as exc:
            raise AlbumNotFound("album contains an unknown track") from exc
        metadata = album.metadata
        return Album(
            id=metadata.id,
            title=metadata.title,
            artist=metadata.artist,
            tracks_count=len(tracks),
            year=metadata.year,
            version=metadata.version,
            maximum_bit_depth=metadata.maximum_bit_depth,
            streamable=metadata.streamable,
            tracks=tracks,
        )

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
                    track_number=1,
                    disc_number=1,
                ),
                downloads={"flac": b"synthetic-flac-data"},
            ),
            FakeTrack(
                metadata=Track(
                    id="track-2",
                    title="So What",
                    artist="Miles Davis",
                    album="Kind of Blue",
                    track_number=1,
                    disc_number=1,
                ),
                downloads={},
            ),
            FakeTrack(
                metadata=Track(
                    id="track-3",
                    title="Freddie Freeloader",
                    artist="Miles Davis",
                    album="Kind of Blue",
                    track_number=2,
                    disc_number=1,
                ),
                downloads={"flac": b"synthetic-flac-data-2"},
            ),
        ],
        [
            FakeAlbum(
                metadata=Album(
                    id="album-1",
                    title="Kind of Blue",
                    artist="Miles Davis",
                    tracks_count=2,
                    year=1959,
                    maximum_bit_depth=24,
                ),
                track_ids=("track-1", "track-3"),
            )
        ],
    )
