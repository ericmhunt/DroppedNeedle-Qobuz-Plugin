"""Direct Qobuz client interface and HTTP implementation.

The HTTP flow is modeled on the direct Qobuz client in QobuzDLX. App credentials
are resolved from the public Web Player assets at runtime and are kept in memory
only. This is an unofficial integration; endpoint behavior may change.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import ipaddress
import re
import time
import uuid
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlsplit

API_BASE = "https://www.qobuz.com/api.json/0.2"
WEB_BASE = "https://play.qobuz.com"
PLAYER_URL = "https://play.qobuz.com/"
DEFAULT_QUALITY = "flac24_max"
QUALITY_FORMATS = {
    "mp3_320": 5,
    "flac16": 6,
    "flac24": 7,
    "flac24_max": 27,
}
FORMAT_EXTENSIONS = {5: ".mp3", 6: ".flac", 7: ".flac", 27: ".flac"}
SECRET_TAIL_LENGTH = 44
ALBUM_TRACK_PAGE_SIZE = 50
MAX_ALBUM_TRACKS = 100
MAX_TRACK_BYTES = 512 * 1024 * 1024
MAX_ALBUM_BYTES = 1024 * 1024 * 1024

_WEB_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/149.0.0.0 Safari/537.36"
    ),
}
_API_HEADERS = {
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "Origin": "https://play.qobuz.com",
    "Referer": PLAYER_URL,
    "User-Agent": _WEB_HEADERS["User-Agent"],
}
_MEDIA_HEADERS = {
    "Accept": "*/*",
    "Accept-Encoding": "identity",
    "Referer": PLAYER_URL,
    "User-Agent": _WEB_HEADERS["User-Agent"],
}

_BUNDLE_PATH_PATTERNS = (
    re.compile(r'<script[^>]+src=[\'"]([^\'"]*/resources/[^\'"]+/bundle\.js)[\'"]', re.IGNORECASE),
    re.compile(r'[\'"]([^\'"]*/resources/[^\'"]+/bundle\.js)[\'"]'),
)
_APP_ID_SECRET = re.compile(
    r'production:\s*\{\s*api:\s*\{\s*appId:\s*[\'"](\d+)[\'"]\s*,\s*appSecret:\s*[\'"]([^\'"]+)',
)
_APP_ID = re.compile(r'(?:app_id|appId)\s*:\s*[\'"](\d+)[\'"]')
_APP_SECRET = re.compile(r'appSecret\s*:\s*[\'"]([a-fA-F0-9]{32})[\'"]')
_HEX_SECRET = re.compile(r"[\'\"]([a-fA-F0-9]{32})[\'\"]")
_SEED = re.compile(r'[A-Za-z_$][\w$]*\.initialSeed\([\'"]([\w=]+)[\'"]\s*,\s*window\.utimezone\.([a-z]+)\)')
_BERLIN_INFO = re.compile(
    r'name:[\'"][A-Za-z/]+/Berlin[\'"]\s*,\s*info:[\'"]([\w=]+)[\'"]\s*,\s*extras:[\'"]([\w=]+)[\'"]'
)


@dataclass(frozen=True, slots=True)
class Track:
    id: str
    title: str
    artist: str
    album: str
    duration_seconds: int | None = None
    track_number: int | None = None
    disc_number: int | None = None
    streamable: bool | None = None


@dataclass(frozen=True, slots=True)
class Album:
    id: str
    title: str
    artist: str
    tracks_count: int = 0
    year: int | None = None
    version: str = ""
    maximum_bit_depth: int = 0
    streamable: bool = True
    tracks: tuple[Track, ...] = ()


@dataclass(frozen=True, slots=True)
class DownloadGrant:
    """A short-lived, provider-issued authorization for one track and format."""

    grant_id: str
    track_id: str
    quality: str
    filename: str
    size_bytes: int


class QobuzAPIError(Exception):
    """Base error for provider operations."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class TrackNotFound(QobuzAPIError):
    """The provider does not know the requested track."""


class AlbumNotFound(QobuzAPIError):
    """The provider does not know the requested album."""


class DownloadNotAuthorized(QobuzAPIError):
    """The provider did not return a downloadable full-track URL."""


class QobuzAPI(Protocol):
    def is_configured(self) -> bool: ...

    async def check_connection(self) -> None: ...

    async def search_tracks(self, query: str, *, limit: int = 50) -> list[Track]:
        """Search catalog metadata without returning audio data."""
        ...

    async def search_albums(self, query: str, *, limit: int = 50) -> list[Album]:
        """Search album metadata without returning audio data."""
        ...

    async def get_album(self, album_id: str) -> Album:
        """Fetch one album with its complete, ordered track list."""
        ...

    async def request_download(self, track_id: str, quality: str) -> DownloadGrant:
        """Ask Qobuz for a signed URL for this exact track and quality."""
        ...

    async def download(self, grant: DownloadGrant) -> bytes:
        """Retrieve the content covered by a previously issued grant."""
        ...


class QobuzHTTPAPI:
    """Direct Qobuz API client using DroppedNeedle's injected asynchronous HTTP client."""

    def __init__(self, context: Any) -> None:
        self.ctx = context
        self._app_credentials: tuple[str, str] | None = None
        self._app_candidates: tuple[str, tuple[str, ...]] | None = None
        self._session_token = ""
        self._session_identity = ""
        self._download_urls: dict[str, str] = {}
        self._auth_lock = asyncio.Lock()

    def is_configured(self) -> bool:
        return bool(self._setting("user_id") and self._setting("auth_token"))

    async def check_connection(self) -> None:
        user = await self._authenticated_get("user/get")
        expected_id = self._setting("user_id")
        if expected_id and str(user.get("id", "")) != expected_id:
            self._session_token = ""
            self._session_identity = ""
            raise QobuzAPIError("Qobuz user ID does not match the supplied auth token")

    async def search_tracks(self, query: str, *, limit: int = 50) -> list[Track]:
        clean_query = query.strip()
        if not clean_query:
            return []
        body = await self._authenticated_get(
            "track/search",
            {"query": clean_query, "limit": str(max(1, min(int(limit), 100))), "offset": "0"},
        )
        page = body.get("tracks")
        items = page.get("items", []) if isinstance(page, dict) else []
        if not isinstance(items, list):
            raise QobuzAPIError("Qobuz returned an invalid track-search response")

        tracks: list[Track] = []
        for item in items:
            track = _parse_track(item)
            if track is not None:
                tracks.append(track)
        return tracks

    async def search_albums(self, query: str, *, limit: int = 50) -> list[Album]:
        clean_query = query.strip()
        if not clean_query:
            return []
        body = await self._authenticated_get(
            "album/search",
            {"query": clean_query, "limit": str(max(1, min(int(limit), 100))), "offset": "0"},
        )
        page = body.get("albums")
        if not isinstance(page, dict) or not isinstance(page.get("items"), list):
            raise QobuzAPIError("Qobuz returned an invalid album-search response")
        items = page["items"]

        albums: list[Album] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            album = _parse_album(item)
            if album is not None:
                albums.append(album)
        return albums

    async def get_album(self, album_id: str) -> Album:
        clean_album_id = album_id.strip()
        if (
            not clean_album_id
            or len(clean_album_id) > 128
            or any(ord(char) < 32 for char in clean_album_id)
        ):
            raise AlbumNotFound("Qobuz album ID is invalid")

        offset = 0
        expected_total: int | None = None
        album: Album | None = None
        tracks: list[Track] = []
        seen_track_ids: set[str] = set()
        while True:
            try:
                body = await self._authenticated_get(
                    "album/get",
                    {
                        "album_id": clean_album_id,
                        "limit": str(ALBUM_TRACK_PAGE_SIZE),
                        "offset": str(offset),
                    },
                )
            except QobuzAPIError as exc:
                if exc.status_code == 404:
                    raise AlbumNotFound("Qobuz could not find this album") from exc
                raise

            page_album = _parse_album(body, fallback_id=clean_album_id)
            if page_album is None:
                raise QobuzAPIError("Qobuz returned invalid album details")
            if page_album.id != clean_album_id:
                raise QobuzAPIError("Qobuz returned details for a different album")
            album = album or page_album
            page = body.get("tracks")
            if not isinstance(page, dict) or not isinstance(page.get("items"), list):
                raise QobuzAPIError("Qobuz returned an invalid album track listing")
            items = page["items"]
            reported_total = _positive_int(page.get("total")) or album.tracks_count or None
            if reported_total is not None:
                if expected_total is not None and reported_total != expected_total:
                    raise QobuzAPIError("Qobuz returned inconsistent album track totals")
                expected_total = reported_total
                if expected_total > MAX_ALBUM_TRACKS:
                    raise QobuzAPIError(
                        f"Qobuz album exceeds the plugin's {MAX_ALBUM_TRACKS}-track limit"
                    )
                if len(tracks) > expected_total:
                    raise QobuzAPIError("Qobuz album contains more tracks than its declared total")

            for item in items:
                track = _parse_track(item, album=album)
                if track is None:
                    raise QobuzAPIError("Qobuz album contains an invalid track")
                if track.id in seen_track_ids:
                    raise QobuzAPIError("Qobuz album pagination returned a duplicate track")
                seen_track_ids.add(track.id)
                tracks.append(track)
                if expected_total is not None and len(tracks) > expected_total:
                    raise QobuzAPIError("Qobuz album contains more tracks than its declared total")
                if len(tracks) > MAX_ALBUM_TRACKS:
                    raise QobuzAPIError(
                        f"Qobuz album exceeds the plugin's {MAX_ALBUM_TRACKS}-track limit"
                    )

            if expected_total is not None:
                if len(tracks) >= expected_total or not items:
                    break
            # Without a total, a short page is the only signal that pagination is complete.
            elif len(items) < ALBUM_TRACK_PAGE_SIZE:
                break
            next_offset = len(tracks)
            if next_offset <= offset:
                raise QobuzAPIError("Qobuz album pagination did not advance")
            offset = next_offset

        if expected_total is not None and len(tracks) < expected_total:
            raise QobuzAPIError("Qobuz returned an incomplete album track listing")
        if album is None:
            raise AlbumNotFound("Qobuz could not find this album")
        return Album(
            id=album.id,
            title=album.title,
            artist=album.artist,
            tracks_count=len(tracks),
            year=album.year,
            version=album.version,
            maximum_bit_depth=album.maximum_bit_depth,
            streamable=album.streamable,
            tracks=tuple(tracks),
        )

    async def request_download(self, track_id: str, quality: str) -> DownloadGrant:
        if not track_id.isdigit():
            raise TrackNotFound("Qobuz track ID is invalid")
        format_id = QUALITY_FORMATS.get(quality.casefold())
        if format_id is None:
            raise QobuzAPIError("audio quality setting must be flac24_max, flac24, flac16, or mp3_320")

        await self._ensure_authenticated()
        app_id, candidates = await self._get_app_candidates()
        if self._app_credentials is not None:
            candidates = (self._app_credentials[1],)

        body: dict[str, Any] | None = None
        last_signature_error: QobuzAPIError | None = None
        for app_secret in candidates:
            timestamp = int(time.time())
            try:
                body = await self._authenticated_get(
                    "track/getFileUrl",
                    {
                        "request_ts": str(timestamp),
                        "request_sig": sign_file_url(track_id, format_id, timestamp, app_secret),
                        "track_id": track_id,
                        "format_id": str(format_id),
                        "intent": "stream",
                    },
                )
            except QobuzAPIError as exc:
                if exc.status_code == 404:
                    raise TrackNotFound("Qobuz could not find a file for this track") from exc
                if exc.status_code == 400:
                    last_signature_error = exc
                    continue
                raise

            self._app_credentials = (app_id, app_secret)
            break

        if body is None:
            raise QobuzAPIError(
                "Qobuz rejected the signed track URL using the current Web Player app credentials",
                status_code=last_signature_error.status_code if last_signature_error else None,
            )

        if body.get("sample") is True:
            raise DownloadNotAuthorized("Qobuz returned only a preview for this track")
        url = body.get("url")
        if not isinstance(url, str) or not _is_safe_download_url(url):
            raise DownloadNotAuthorized("Qobuz did not return a usable HTTPS track URL")

        actual_format = _positive_int(body.get("format_id")) or format_id
        extension = FORMAT_EXTENSIONS.get(actual_format)
        if extension is None:
            raise DownloadNotAuthorized("Qobuz returned an unsupported audio format")
        grant_id = uuid.uuid4().hex
        self._download_urls[grant_id] = url
        return DownloadGrant(
            grant_id=grant_id,
            track_id=track_id,
            quality=quality,
            filename=f"track-{track_id}{extension}",
            size_bytes=0,
        )

    async def download(self, grant: DownloadGrant) -> bytes:
        url = self._download_urls.pop(grant.grant_id, None)
        if not url:
            raise DownloadNotAuthorized("download URL is missing or has already been used")
        if not _is_safe_download_url(url):
            raise DownloadNotAuthorized("Qobuz returned an unsafe download URL")
        try:
            response = await self.ctx.http.get(url, headers=_MEDIA_HEADERS, timeout=90.0)
        except Exception as exc:  # do not leak a signed URL from the HTTP error
            raise QobuzAPIError("Qobuz track download failed due to a network error") from exc

        status = int(getattr(response, "status_code", 0) or 0)
        if status < 200 or status >= 300:
            raise QobuzAPIError(f"Qobuz track download returned HTTP {status}", status_code=status)
        content = getattr(response, "content", b"")
        if not isinstance(content, bytes) or not content:
            raise QobuzAPIError("Qobuz returned an empty track file")
        if len(content) > MAX_TRACK_BYTES:
            raise QobuzAPIError("Qobuz track exceeds the plugin's 512 MiB transfer limit")
        return content

    async def _authenticated_get(self, endpoint: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        await self._ensure_authenticated()
        app_id, _ = await self._get_app_candidates()
        response = await self._api_get(endpoint, params or {}, app_id=app_id, token=self._session_token)
        return _json_response(response, endpoint)

    async def _ensure_authenticated(self) -> None:
        if not self.is_configured():
            raise QobuzAPIError("enter both a Qobuz user ID and auth token")
        identity = self._identity_fingerprint()
        if self._session_token and self._session_identity == identity:
            return

        async with self._auth_lock:
            identity = self._identity_fingerprint()
            if self._session_token and self._session_identity == identity:
                return
            self._session_token = ""
            app_id, _ = await self._get_app_candidates()
            token = self._setting("auth_token")
            user = await self._api_get_json(
                "user/get", {}, app_id=app_id, token=token
            )
            expected_id = self._setting("user_id")
            if str(user.get("id", "")) != expected_id:
                raise QobuzAPIError("Qobuz user ID does not match the supplied auth token")
            self._session_token = token
            self._session_identity = identity


    async def _get_app_candidates(self) -> tuple[str, tuple[str, ...]]:
        if self._app_candidates is not None:
            return self._app_candidates

        page = await self._web_get(f"{WEB_BASE}/login")
        bundle_path = _find_bundle_path(page)
        if bundle_path is None:
            raise QobuzAPIError("Qobuz Web Player login page did not identify its JavaScript bundle")
        bundle_url = bundle_path if bundle_path.startswith("https://") else f"{WEB_BASE}{bundle_path}"
        bundle = await self._web_get(bundle_url)
        app_id, secrets = extract_app_credentials(bundle)
        if not app_id or not secrets:
            raise QobuzAPIError("could not find app credentials in the current Qobuz Web Player bundle")

        self._app_candidates = (app_id, tuple(secrets[:3]))
        return self._app_candidates

    async def _web_get(self, url: str) -> str:
        try:
            response = await self.ctx.http.get(url, headers=_WEB_HEADERS, timeout=120.0)
        except Exception as exc:  # avoid leaking request details to plugin logs
            raise QobuzAPIError("could not reach the Qobuz Web Player") from exc
        status = int(getattr(response, "status_code", 0) or 0)
        if status < 200 or status >= 300:
            raise QobuzAPIError(f"Qobuz Web Player returned HTTP {status}", status_code=status)
        text = getattr(response, "text", "")
        if not isinstance(text, str):
            raise QobuzAPIError("Qobuz Web Player returned an invalid text response")
        return text

    async def _api_get(
        self,
        endpoint: str,
        params: dict[str, str],
        *,
        app_id: str,
        token: str,
    ) -> Any:
        headers = dict(_API_HEADERS)
        headers["X-App-Id"] = app_id
        if token:
            headers["X-User-Auth-Token"] = token
        ordered_params = dict(sorted(params.items()))
        try:
            return await self.ctx.http.get(
                f"{API_BASE}/{endpoint}",
                params=ordered_params,
                headers=headers,
                timeout=30.0,
            )
        except Exception as exc:  # do not log URL or signed parameters
            raise QobuzAPIError(f"Qobuz request to {endpoint} failed due to a network error") from exc

    async def _api_get_json(
        self,
        endpoint: str,
        params: dict[str, str],
        *,
        app_id: str,
        token: str,
    ) -> dict[str, Any]:
        response = await self._api_get(endpoint, params, app_id=app_id, token=token)
        return _json_response(response, endpoint)


    def _setting(self, key: str) -> str:
        value = self.ctx.settings.get(key, "")
        return value.strip() if isinstance(value, str) else str(value or "").strip()

    def _identity_fingerprint(self) -> str:
        values = ("token", self._setting("user_id"), self._setting("auth_token"))
        return hashlib.sha256("\0".join(values).encode("utf-8")).hexdigest()


def _parse_album(
    item: dict[str, Any], *, fallback_id: str | None = None
) -> Album | None:
    album_id = item.get("id", fallback_id)
    title = item.get("title")
    if (
        isinstance(album_id, bool)
        or not isinstance(album_id, (str, int))
        or not str(album_id).strip()
        or not isinstance(title, str)
        or not title.strip()
    ):
        return None
    artist = _person_name(item.get("artist"))
    if not artist:
        artists = item.get("artists")
        if isinstance(artists, list):
            main_artist = next(
                (
                    candidate
                    for candidate in artists
                    if isinstance(candidate, dict)
                    and isinstance(candidate.get("roles"), list)
                    and "main-artist" in candidate["roles"]
                ),
                None,
            )
            artist = _person_name(main_artist) or next(
                (_person_name(candidate) for candidate in artists if isinstance(candidate, dict)),
                "",
            )
    streamable = item.get("streamable")
    return Album(
        id=str(album_id),
        title=title.strip(),
        artist=artist,
        tracks_count=_positive_int(item.get("tracks_count")) or 0,
        year=_release_year(item.get("release_date_original") or item.get("release_date")),
        version=str(item.get("version") or "").strip(),
        maximum_bit_depth=_positive_int(item.get("maximum_bit_depth")) or 0,
        streamable=streamable if isinstance(streamable, bool) else True,
    )


def _parse_track(item: Any, *, album: Album | None = None) -> Track | None:
    if not isinstance(item, dict):
        return None
    track_id = item.get("id")
    title = item.get("title")
    if (
        isinstance(track_id, bool)
        or not isinstance(track_id, (str, int))
        or not str(track_id).strip()
        or not isinstance(title, str)
        or not title.strip()
    ):
        return None
    album_data = item.get("album")
    album_artist = album.artist if album is not None else _person_name(
        album_data.get("artist") if isinstance(album_data, dict) else None
    )
    album_title = album.title if album is not None else (
        album_data.get("title", "") if isinstance(album_data, dict) else ""
    )
    streamable = item.get("streamable")
    return Track(
        id=str(track_id),
        title=title.strip(),
        artist=_person_name(item.get("performer")) or album_artist,
        album=str(album_title or "").strip(),
        duration_seconds=_positive_int(item.get("duration")),
        track_number=_positive_int(item.get("track_number")),
        disc_number=_positive_int(item.get("media_number")),
        streamable=streamable if isinstance(streamable, bool) else None,
    )


def _release_year(value: Any) -> int | None:
    if isinstance(value, int):
        return value if 1000 <= value <= 9999 else None
    if not isinstance(value, str):
        return None
    match = re.match(r"\s*(\d{4})", value)
    if not match:
        return None
    year = int(match.group(1))
    return year if 1000 <= year <= 9999 else None


def sign_file_url(track_id: str | int, format_id: int, timestamp: int, app_secret: str) -> str:
    """Create the `track/getFileUrl` signature used by the QobuzDLX client."""
    signature_input = (
        f"trackgetFileUrlformat_id{format_id}intentstreamtrack_id{track_id}{timestamp}{app_secret}"
    )
    return hashlib.md5(signature_input.encode("utf-8")).hexdigest()


def extract_app_credentials(bundle: str) -> tuple[str | None, list[str]]:
    """Extract candidate app credentials from a fetched public Web Player bundle."""
    paired = _APP_ID_SECRET.search(bundle)
    app_id = paired.group(1) if paired else None
    if app_id is None:
        match = _APP_ID.search(bundle)
        app_id = match.group(1) if match else None

    candidates: list[str] = []
    seed_matches = list(_SEED.finditer(bundle))
    seed_matches.sort(key=lambda match: match.group(2).casefold() != "berlin")
    for seed_match in seed_matches:
        zone = seed_match.group(2)
        zone_name = zone[:1].upper() + zone[1:]
        if zone.casefold() == "berlin":
            info_match = _BERLIN_INFO.search(bundle)
        else:
            info_pattern = re.compile(
                rf'name:[\'"][A-Za-z/]+/{re.escape(zone_name)}[\'"]\s*,\s*'
                rf'info:[\'"]([\w=]+)[\'"]\s*,\s*extras:[\'"]([\w=]+)[\'"]'
            )
            info_match = info_pattern.search(bundle)
        if not info_match:
            continue
        combined = seed_match.group(1) + info_match.group(1) + info_match.group(2)
        payload = combined[:-SECRET_TAIL_LENGTH] if len(combined) > SECRET_TAIL_LENGTH else ""
        try:
            decoded = base64.b64decode(payload, validate=True).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            continue
        if decoded:
            candidates.append(decoded)

    if paired:
        candidates.append(paired.group(2))
    candidates.extend(match.group(1) for match in _APP_SECRET.finditer(bundle))
    candidates.extend(match.group(1) for match in _HEX_SECRET.finditer(bundle))
    unique: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        if candidate and candidate not in seen:
            seen.add(candidate)
            unique.append(candidate)
    return app_id, unique


def _find_bundle_path(login_page: str) -> str | None:
    for pattern in _BUNDLE_PATH_PATTERNS:
        match = pattern.search(login_page)
        if match:
            return match.group(1)
    return None


def _person_name(value: Any) -> str:
    return str(value.get("name", "")).strip() if isinstance(value, dict) else ""


def _positive_int(value: Any) -> int | None:
    try:
        integer = int(value)
    except (TypeError, ValueError):
        return None
    return integer if integer > 0 else None


def _json_response(response: Any, endpoint: str) -> dict[str, Any]:
    status = int(getattr(response, "status_code", 0) or 0)
    if status < 200 or status >= 300:
        raise QobuzAPIError(f"Qobuz {endpoint} returned HTTP {status}", status_code=status)
    try:
        body = response.json()
    except (ValueError, TypeError, AttributeError) as exc:
        raise QobuzAPIError(f"Qobuz {endpoint} returned invalid JSON", status_code=status) from exc
    if not isinstance(body, dict):
        raise QobuzAPIError(f"Qobuz {endpoint} returned an invalid response", status_code=status)
    return body


def _is_safe_download_url(url: str) -> bool:
    try:
        parsed = urlsplit(url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            return False
        if parsed.port not in (None, 443):
            return False
        hostname = parsed.hostname.rstrip(".").casefold()
        if not hostname or hostname == "localhost" or hostname.endswith(
            (".localhost", ".local", ".internal", ".lan", ".home", ".home.arpa")
        ):
            return False
    except ValueError:
        return False
    try:
        address = ipaddress.ip_address(hostname.strip("[]"))
    except ValueError:
        return "." in hostname
    return address.is_global
