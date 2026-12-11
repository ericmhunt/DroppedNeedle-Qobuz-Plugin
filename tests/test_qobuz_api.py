from __future__ import annotations

import base64
import hashlib
import unittest
from types import SimpleNamespace

from qobuz_api import (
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

    async def post(self, url: str, *, data=None, headers=None, timeout=None):
        call = {
            "method": "POST",
            "url": url,
            "data": dict(data or {}),
            "headers": dict(headers or {}),
            "timeout": timeout,
        }
        self.calls.append(call)
        if url.endswith("/user/login"):
            return FakeResponse(
                200,
                body={"user_auth_token": AUTH_TOKEN, "user": {"id": 77}},
            )
        raise AssertionError(f"unexpected POST {url}")


class QobuzHTTPAPITests(unittest.IsolatedAsyncioTestCase):
    def test_login_mode_is_inferred_from_exclusive_credential_pairs(self) -> None:
        valid_settings = (
            {"username": "listener@example.test", "password": "not-a-real-password"},
            {"user_id": "77", "auth_token": AUTH_TOKEN},
        )
        invalid_settings = (
            {},
            {"username": "listener@example.test"},
            {"user_id": "77"},
            {
                "username": "listener@example.test",
                "password": "not-a-real-password",
                "user_id": "77",
                "auth_token": AUTH_TOKEN,
            },
            {
                "username": "listener@example.test",
                "password": "not-a-real-password",
                "auth_token": AUTH_TOKEN,
            },
        )

        for settings in valid_settings:
            with self.subTest(settings=tuple(settings)):
                api = QobuzHTTPAPI(SimpleNamespace(settings=settings, http=FakeHTTP()))
                self.assertTrue(api.is_configured())

        for settings in invalid_settings:
            with self.subTest(settings=tuple(settings)):
                api = QobuzHTTPAPI(SimpleNamespace(settings=settings, http=FakeHTTP()))
                self.assertFalse(api.is_configured())

    async def test_invalid_or_mixed_login_settings_fail_before_network_requests(self) -> None:
        http = FakeHTTP()
        api = QobuzHTTPAPI(
            SimpleNamespace(
                settings={
                    "username": "listener@example.test",
                    "password": "not-a-real-password",
                    "user_id": "77",
                    "auth_token": AUTH_TOKEN,
                },
                http=http,
            )
        )

        with self.assertRaisesRegex(QobuzAPIError, "leave the other login fields blank"):
            await api.check_connection()
        self.assertEqual(http.calls, [])

    async def test_password_login_and_track_search_use_headers_and_form_post(self) -> None:
        http = FakeHTTP()
        api = QobuzHTTPAPI(
            SimpleNamespace(
                settings={
                    "username": "listener@example.test",
                    "password": "not-a-real-password",
                },
                http=http,
            )
        )

        self.assertTrue(api.is_configured())
        tracks = await api.search_tracks("Miles Davis Blue in Green", limit=20)

        self.assertEqual(len(tracks), 1)
        self.assertEqual(tracks[0].id, "42")
        self.assertEqual(tracks[0].artist, "Miles Davis")
        self.assertEqual(tracks[0].album, "Kind of Blue")
        login = next(call for call in http.calls if call["url"].endswith("/user/login"))
        self.assertEqual(login["method"], "POST")
        self.assertEqual(login["data"]["email"], "listener@example.test")
        self.assertEqual(login["data"]["password"], "not-a-real-password")
        self.assertNotIn("password", login["url"])
        search = next(call for call in http.calls if call["url"].endswith("/track/search"))
        self.assertEqual(search["params"]["query"], "Miles Davis Blue in Green")
        self.assertEqual(search["headers"]["X-User-Auth-Token"], AUTH_TOKEN)
        self.assertNotIn("user_auth_token", search["params"])

    async def test_token_login_checks_the_user_id_and_never_uses_a_password_login(self) -> None:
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
