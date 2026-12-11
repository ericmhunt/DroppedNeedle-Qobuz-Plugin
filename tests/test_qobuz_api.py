from __future__ import annotations

import base64
import hashlib
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from qobuz_api import (
    AlbumNotFound,
    DownloadNotAuthorized,
    QobuzAPIError,
    QobuzHTTPAPI,
    extract_app_credentials,
    sign_file_url,
)

APP_ID = "000000000"
APP_SECRET = "test-only-app-secret"
AUTH_TOKEN = "test-user-token"


def _hidden_secret(secret: str) -> tuple[str, str, str]:
    encoded = base64.b64encode(secret.encode()).decode() + ("T" * 44)
    seed, rest = encoded[:10], encoded[10:]
    info, extras = rest[: len(rest) // 2], rest[len(rest) // 2 :]
    return seed, info, extras


class FakeResponse:
    def __init__(self, status_code: int, body: dict | None = None, *, text: str = "", content: bytes = b"") -> None:
        self.status_code = status_code
        self._body = body or {}
        self.text = text
        self.content = content
        self.headers: dict[str, str] = {}

    def json(self) -> dict:
        return self._body


class FakeHTTP:
    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.download_body = b"realistic synthetic audio bytes"
        self.track_url_body = {
            "url": "https://cdn.qobuz.test/track-file",
            "format_id": 6,
            "sample": False,
        }
        self.bundle_path = "/resources/8.3.0-b029/bundle.js"
        self.bundle_text = (
            f'production:{{api:{{appId:"{APP_ID}",appSecret:"{APP_SECRET}"}}}}'
        )
        self.album_search_items: list[dict[str, Any]] | None = [
            {
                "id": "album:edition-1",
                "title": "Kind of Blue",
                "artist": {"name": "Miles Davis"},
                "tracks_count": 5,
                "release_date_original": "1959-08-17",
                "maximum_bit_depth": 24,
            }
        ]
        self.album_tracks = [
            {
                "id": 101,
                "title": "Blue in Green",
                "performer": {"name": "Miles Davis"},
                "track_number": 4,
                "media_number": 1,
                "duration": 337,
            }
        ]
        self.album_track_total: int | None = None
        self.album_get_status = 200
        self.album_response_id: str | None = None
        self.ignore_album_offset = False

    async def get(self, url: str, *, params=None, headers=None, timeout=None):
        call = {
            "method": "GET",
            "url": url,
            "params": dict(params or {}),
            "headers": dict(headers or {}),
            "timeout": timeout,
        }
        self.calls.append(call)
        if url == "https://play.qobuz.com/login":
            return FakeResponse(200, text=f'<script src="{self.bundle_path}"></script>')
        if url == f"https://play.qobuz.com{self.bundle_path}":
            return FakeResponse(200, text=self.bundle_text)
        if url.endswith("/track/getFileUrl"):
            if "X-User-Auth-Token" not in call["headers"]:
                return FakeResponse(401, body={"message": "authentication required"})
            timestamp = int(call["params"]["request_ts"])
            expected = sign_file_url(
                call["params"]["track_id"],
                int(call["params"]["format_id"]),
                timestamp,
                APP_SECRET,
            )
            if call["params"].get("request_sig") != expected:
                return FakeResponse(400, body={"message": "invalid signature"})
            return FakeResponse(200, body=self.track_url_body)
        if url.endswith("/user/get"):
            return FakeResponse(200, body={"id": 77, "display_name": "Test User"})
        if url.endswith("/album/search"):
            if "X-User-Auth-Token" not in call["headers"]:
                return FakeResponse(401, body={"message": "authentication required"})
            return FakeResponse(200, body={"albums": {"items": self.album_search_items}})
        if url.endswith("/album/get"):
            if self.album_get_status != 200:
                return FakeResponse(self.album_get_status, body={"message": "not found"})
            if "X-User-Auth-Token" not in call["headers"]:
                return FakeResponse(401, body={"message": "authentication required"})
            limit = int(call["params"]["limit"])
            offset = int(call["params"]["offset"])
            total = self.album_track_total
            if total is None:
                total = len(self.album_tracks)
            start = 0 if self.ignore_album_offset else offset
            return FakeResponse(
                200,
                body={
                    "id": self.album_response_id or call["params"]["album_id"],
                    "title": "Kind of Blue",
                    "artist": {"name": "Miles Davis"},
                    "tracks_count": total,
                    "tracks": {"items": self.album_tracks[start : start + limit], "total": total},
                },
            )
        if url.endswith("/track/search"):
            return FakeResponse(
                200,
                body={
                    "tracks": {
                        "items": [
                            {
                                "id": 42,
                                "title": "Blue in Green",
                                "performer": {"name": "Miles Davis"},
                                "album": {
                                    "title": "Kind of Blue",
                                    "artist": {"name": "Miles Davis"},
                                },
                                "duration": 337,
                            }
                        ]
                    }
                },
            )
        if url == "https://cdn.qobuz.test/track-file":
            return FakeResponse(200, content=self.download_body)
        raise AssertionError(f"unexpected GET {url}")


class QobuzHTTPAPITests(unittest.IsolatedAsyncioTestCase):
    def test_only_user_id_and_auth_token_configure_api(self) -> None:
        valid_settings = (
            {"user_id": "77", "auth_token": AUTH_TOKEN},
            {
                "user_id": "77",
                "auth_token": AUTH_TOKEN,
                "username": "legacy-setting",
                "password": "legacy-setting",
            },
        )
        invalid_settings = (
            {},
            {"user_id": "77"},
            {"auth_token": AUTH_TOKEN},
            {"username": "legacy-setting", "password": "legacy-setting"},
        )

        for settings in valid_settings:
            with self.subTest(settings=tuple(settings)):
                api = QobuzHTTPAPI(SimpleNamespace(settings=settings, http=FakeHTTP()))
                self.assertTrue(api.is_configured())

        for settings in invalid_settings:
            with self.subTest(settings=tuple(settings)):
                api = QobuzHTTPAPI(SimpleNamespace(settings=settings, http=FakeHTTP()))
                self.assertFalse(api.is_configured())

    async def test_missing_token_credentials_fail_before_network_requests(self) -> None:
        http = FakeHTTP()
        api = QobuzHTTPAPI(SimpleNamespace(settings={"user_id": "77"}, http=http))

        with self.assertRaisesRegex(QobuzAPIError, "user ID and auth token"):
            await api.check_connection()
        self.assertEqual(http.calls, [])

    async def test_token_login_checks_the_user_id(self) -> None:
        http = FakeHTTP()
        api = QobuzHTTPAPI(
            SimpleNamespace(
                settings={"user_id": "77", "auth_token": AUTH_TOKEN},
                http=http,
            )
        )

        await api.check_connection()

        self.assertFalse(any(call["url"].endswith("/user/login") for call in http.calls))
        user = next(call for call in http.calls if call["url"].endswith("/user/get"))
        self.assertEqual(user["headers"]["X-User-Auth-Token"], AUTH_TOKEN)
        self.assertNotIn("user_auth_token", user["params"])

    async def test_token_login_and_track_search_use_auth_header(self) -> None:
        http = FakeHTTP()
        api = QobuzHTTPAPI(
            SimpleNamespace(
                settings={"user_id": "77", "auth_token": AUTH_TOKEN},
                http=http,
            )
        )

        tracks = await api.search_tracks("Miles Davis Blue in Green", limit=20)

        self.assertEqual(len(tracks), 1)
        self.assertEqual(tracks[0].id, "42")
        self.assertEqual(tracks[0].artist, "Miles Davis")
        self.assertEqual(tracks[0].album, "Kind of Blue")
        search = next(call for call in http.calls if call["url"].endswith("/track/search"))
        self.assertEqual(search["params"]["query"], "Miles Davis Blue in Green")
        self.assertEqual(search["headers"]["X-User-Auth-Token"], AUTH_TOKEN)
        self.assertNotIn("user_auth_token", search["params"])

    async def test_album_search_parses_metadata_and_sends_token_header(self) -> None:
        http = FakeHTTP()
        api = QobuzHTTPAPI(
            SimpleNamespace(settings={"user_id": "77", "auth_token": AUTH_TOKEN}, http=http)
        )

        albums = await api.search_albums("Miles Davis Kind of Blue", limit=20)

        self.assertEqual(len(albums), 1)
        self.assertEqual(albums[0].id, "album:edition-1")
        self.assertEqual(albums[0].artist, "Miles Davis")
        self.assertEqual(albums[0].year, 1959)
        search = next(call for call in http.calls if call["url"].endswith("/album/search"))
        self.assertEqual(search["params"]["query"], "Miles Davis Kind of Blue")
        self.assertEqual(search["headers"]["X-User-Auth-Token"], AUTH_TOKEN)
        self.assertNotIn("user_auth_token", search["params"])

    async def test_album_get_paginates_and_returns_ordered_complete_tracks(self) -> None:
        http = FakeHTTP()
        http.album_tracks = [
            {"id": index + 100, "title": f"Track {index + 1}", "track_number": index + 1}
            for index in range(52)
        ]
        api = QobuzHTTPAPI(
            SimpleNamespace(settings={"user_id": "77", "auth_token": AUTH_TOKEN}, http=http)
        )

        album = await api.get_album("album:edition-1")

        self.assertEqual(album.id, "album:edition-1")
        self.assertEqual(album.tracks_count, 52)
        self.assertEqual([track.id for track in album.tracks[:2]], ["100", "101"])
        pages = [call for call in http.calls if call["url"].endswith("/album/get")]
        self.assertEqual([call["params"]["offset"] for call in pages], ["0", "50"])
        self.assertTrue(all(call["headers"]["X-User-Auth-Token"] == AUTH_TOKEN for call in pages))
        self.assertTrue(all("extra" not in call["params"] for call in pages))

    async def test_album_get_rejects_incomplete_and_over_limit_track_lists(self) -> None:
        http = FakeHTTP()
        http.album_tracks = [{"id": 1, "title": "Only track"}]
        http.album_track_total = 2
        api = QobuzHTTPAPI(
            SimpleNamespace(settings={"user_id": "77", "auth_token": AUTH_TOKEN}, http=http)
        )
        with self.assertRaisesRegex(QobuzAPIError, "incomplete"):
            await api.get_album("album:edition-1")

        http.album_track_total = 101
        with self.assertRaisesRegex(QobuzAPIError, "100-track limit"):
            await api.get_album("album:edition-1")

    async def test_album_get_pages_until_a_short_page_when_total_is_missing(self) -> None:
        http = FakeHTTP()
        http.album_tracks = [
            {"id": index + 100, "title": f"Track {index + 1}"} for index in range(51)
        ]
        http.album_track_total = -1
        api = QobuzHTTPAPI(
            SimpleNamespace(settings={"user_id": "77", "auth_token": AUTH_TOKEN}, http=http)
        )

        album = await api.get_album("album:edition-1")

        self.assertEqual(album.tracks_count, 51)
        pages = [call for call in http.calls if call["url"].endswith("/album/get")]
        self.assertEqual([call["params"]["offset"] for call in pages], ["0", "50"])

    async def test_album_get_rejects_duplicate_page_results(self) -> None:
        http = FakeHTTP()
        http.album_tracks = [
            {"id": index + 100, "title": f"Track {index + 1}"} for index in range(52)
        ]
        http.ignore_album_offset = True
        api = QobuzHTTPAPI(
            SimpleNamespace(settings={"user_id": "77", "auth_token": AUTH_TOKEN}, http=http)
        )

        with self.assertRaisesRegex(QobuzAPIError, "duplicate track"):
            await api.get_album("album:edition-1")

    async def test_album_get_rejects_a_mismatched_response_identity(self) -> None:
        http = FakeHTTP()
        http.album_response_id = "different-album"
        api = QobuzHTTPAPI(
            SimpleNamespace(settings={"user_id": "77", "auth_token": AUTH_TOKEN}, http=http)
        )

        with self.assertRaisesRegex(QobuzAPIError, "different album"):
            await api.get_album("album:edition-1")

    async def test_album_get_maps_not_found_and_rejects_malformed_search(self) -> None:
        http = FakeHTTP()
        api = QobuzHTTPAPI(
            SimpleNamespace(settings={"user_id": "77", "auth_token": AUTH_TOKEN}, http=http)
        )
        http.album_get_status = 404
        with self.assertRaises(AlbumNotFound):
            await api.get_album("missing-album")

        http.album_search_items = None
        with self.assertRaisesRegex(QobuzAPIError, "invalid album-search"):
            await api.search_albums("Miles Davis")

    async def test_track_download_obeys_configured_transfer_limit(self) -> None:
        http = FakeHTTP()
        api = QobuzHTTPAPI(
            SimpleNamespace(settings={"user_id": "77", "auth_token": AUTH_TOKEN}, http=http)
        )
        grant = await api.request_download("42", "flac24_max")
        with patch("qobuz_api.MAX_TRACK_BYTES", len(http.download_body) - 1), self.assertRaisesRegex(
            QobuzAPIError, "512 MiB transfer limit"
        ):
            await api.download(grant)

    async def test_token_mode_rejects_a_mismatched_user_id(self) -> None:
        http = FakeHTTP()
        api = QobuzHTTPAPI(
            SimpleNamespace(
                settings={"user_id": "999", "auth_token": AUTH_TOKEN},
                http=http,
            )
        )

        with self.assertRaisesRegex(QobuzAPIError, "does not match"):
            await api.check_connection()

    async def test_signed_download_uses_the_provider_url_and_rejects_preview_only(self) -> None:
        http = FakeHTTP()
        api = QobuzHTTPAPI(
            SimpleNamespace(
                settings={
                    "user_id": "77",
                    "auth_token": AUTH_TOKEN,
                },
                http=http,
            )
        )

        grant = await api.request_download("42", "flac24_max")
        self.assertEqual(grant.track_id, "42")
        self.assertEqual(grant.filename, "track-42.flac")
        get_url = next(call for call in http.calls if call["url"].endswith("/track/getFileUrl") and "X-User-Auth-Token" in call["headers"])
        self.assertEqual(get_url["params"]["intent"], "stream")
        self.assertEqual(get_url["headers"]["X-User-Auth-Token"], AUTH_TOKEN)
        self.assertNotIn("user_auth_token", get_url["params"])
        file_url_calls = [call for call in http.calls if call["url"].endswith("/track/getFileUrl")]
        self.assertTrue(file_url_calls)
        self.assertTrue(all("X-User-Auth-Token" in call["headers"] for call in file_url_calls))

        content = await api.download(grant)
        self.assertEqual(content, http.download_body)

        http.track_url_body = {
            "url": "https://cdn.qobuz.test/track-file",
            "format_id": 5,
            "sample": False,
        }
        mp3_grant = await api.request_download("42", "flac24_max")
        self.assertEqual(mp3_grant.filename, "track-42.mp3")

        http.track_url_body["format_id"] = 99
        with self.assertRaisesRegex(DownloadNotAuthorized, "unsupported audio format"):
            await api.request_download("42", "flac24_max")

        http.track_url_body = {"url": "https://cdn.qobuz.test/preview", "sample": True}
        with self.assertRaises(DownloadNotAuthorized):
            await api.request_download("42", "flac24_max")

        for unsafe_url in (
            "http://cdn.qobuz.test/track-file",
            "https://127.0.0.1/track-file",
            "https://10.1.2.3/track-file",
            "https://[::1]/track-file",
            "https://localhost/track-file",
            "https://intranet/track-file",
            "https://cdn.qobuz.test:8443/track-file",
            "https://user:password@cdn.qobuz.test/track-file",
        ):
            with self.subTest(url=unsafe_url), self.assertRaises(DownloadNotAuthorized):
                http.track_url_body = {
                    "url": unsafe_url,
                    "format_id": 6,
                    "sample": False,
                }
                await api.request_download("42", "flac24_max")

    async def test_signed_download_tries_remaining_candidates_with_the_account_token(self) -> None:
        http = FakeHTTP()
        wrong_secret = "a" * 32
        seed, info, extras = _hidden_secret(wrong_secret)
        http.bundle_text = (
            f'production:{{api:{{appId:"{APP_ID}",appSecret:"{APP_SECRET}"}}}} '
            f'a.initialSeed("{seed}",window.utimezone.berlin) '
            f'name:"Europe/Berlin",info:"{info}",extras:"{extras}"'
        )
        api = QobuzHTTPAPI(
            SimpleNamespace(
                settings={"user_id": "77", "auth_token": AUTH_TOKEN},
                http=http,
            )
        )

        grant = await api.request_download("42", "flac24_max")

        self.assertEqual(grant.filename, "track-42.flac")
        file_url_calls = [call for call in http.calls if call["url"].endswith("/track/getFileUrl")]
        self.assertEqual(len(file_url_calls), 2)
        self.assertTrue(all("X-User-Auth-Token" in call["headers"] for call in file_url_calls))

    async def test_app_credentials_are_extracted_without_fallback_constants(self) -> None:
        tail = "T" * 44
        encoded = base64.b64encode(APP_SECRET.encode()).decode() + tail
        seed, rest = encoded[:10], encoded[10:]
        info, extras = rest[: len(rest) // 2], rest[len(rest) // 2 :]
        bundle = (
            f'config={{app_id:"{APP_ID}"}} '
            f'a.initialSeed("{seed}",window.utimezone.berlin) '
            f'name:"Europe/Berlin",info:"{info}",extras:"{extras}"'
        )

        app_id, candidates = extract_app_credentials(bundle)

        self.assertEqual(app_id, APP_ID)
        self.assertEqual(candidates[0], APP_SECRET)

    def test_file_url_signature_matches_reference_formula(self) -> None:
        expected = hashlib.md5(
            f"trackgetFileUrlformat_id27intentstreamtrack_id42{1700000000}{APP_SECRET}".encode()
        ).hexdigest()
        self.assertEqual(sign_file_url("42", 27, 1700000000, APP_SECRET), expected)


if __name__ == "__main__":
    unittest.main()
