from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import tomllib
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests.fakes import plugin_sdk

# The host supplies this module at runtime; unit tests use the same-shaped local stand-in.
sys.modules["droppedneedle_plugin"] = plugin_sdk

from plugin import JOB_PREFIX, SOURCE, QobuzPlugin
from tests.fakes.fake_qobuz_api import FakeTrack, sample_fake_qobuz_api


class MemoryLogger:
    def __init__(self) -> None:
        self.warnings: list[str] = []

    def warning(self, message: str, *args: object) -> None:
        self.warnings.append(message % args if args else message)


class QobuzPluginTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.context = SimpleNamespace(
            data_dir=Path(self.temp_dir.name),
            settings={},
            scoring=plugin_sdk.ScoringHelper(),
            logger=MemoryLogger(),
        )
        self.api = sample_fake_qobuz_api()
        self.plugin = QobuzPlugin(self.context, self.api)

    def assert_no_album_staging_directories(self) -> None:
        downloads = self.context.data_dir / "downloads"
        if downloads.exists():
            self.assertEqual(list(downloads.glob(".stage-qobuz-*")), [])

    async def test_injected_fake_api_is_configured_for_offline_tests(self) -> None:
        health = await self.plugin.health_check()

        self.assertTrue(self.plugin.is_configured())
        self.assertEqual(health.status, "ok")

    async def test_production_plugin_requires_login_settings(self) -> None:
        production = QobuzPlugin(self.context)

        self.assertFalse(production.is_configured())
        health = await production.health_check()
        self.assertEqual(health.status, "error")
        self.assertIn("user ID and auth token", health.message)

    async def test_search_track_returns_fixture_metadata_and_stable_payload(self) -> None:
        results = await self.plugin.search_track(
            "Miles Davis", "Blue in Green", "Kind of Blue", duration_seconds=337
        )

        self.assertEqual(len(results), 1)
        result = results[0]
        self.assertEqual(result.source, SOURCE)
        self.assertEqual(result.plugin.title, "Miles Davis - Blue in Green (Kind of Blue)")
        self.assertEqual(result.plugin.score, 1.0)
        self.assertEqual(result.plugin.files, [])
        self.assertEqual(
            json.loads(result.plugin.payload),
            {
                "track_id": "track-1",
                "quality": "flac24_max",
                "artist": "Miles Davis",
                "title": "Blue in Green",
                "album": "Kind of Blue",
            },
        )

    async def test_empty_track_query_and_album_search_return_no_results(self) -> None:
        self.assertEqual(await self.plugin.search_track("", ""), [])
        self.assertEqual(await self.plugin.search_album("", ""), [])

    async def test_album_search_returns_folder_mode_metadata_and_payload(self) -> None:
        results = await self.plugin.search_album("Miles Davis", "Kind of Blue", 1959, 2)

        self.assertEqual(len(results), 1)
        result = results[0]
        self.assertEqual(result.source, SOURCE)
        self.assertEqual(result.plugin.title, "Miles Davis - Kind of Blue (1959)")
        self.assertEqual(result.plugin.score, 1.0)
        self.assertEqual(result.plugin.files, [])
        self.assertEqual(
            json.loads(result.plugin.payload),
            {
                "album_id": "album-1",
                "quality": "flac24_max",
                "artist": "Miles Davis",
                "title": "Kind of Blue",
                "year": 1959,
                "track_count": 2,
            },
        )

    async def test_album_filename_sanitizes_provider_metadata(self) -> None:
        album = await self.api.get_album("album-1")
        hostile_track = replace(
            album.tracks[0], artist="../../outside", title="bad/.." + chr(92) + "name" + chr(0)
        )

        filename = self.plugin._filename_for_album_track(
            "../../provider.flac", album, hostile_track, 1
        )

        self.assertEqual(Path(filename).name, filename)
        self.assertNotIn("/", filename)
        self.assertNotIn(chr(92), filename)
        self.assertTrue(all(ord(char) >= 32 for char in filename))

    async def test_album_enqueue_downloads_all_tracks_and_lifecycle_works(self) -> None:
        result = (await self.plugin.search_album("Miles Davis", "Kind of Blue"))[0].plugin
        request = plugin_sdk.EnqueueRequest(
            task_id="album-task",
            source=SOURCE,
            payload=result.payload,
        )

        handle = await self.plugin.enqueue(request)
        self.assert_no_album_staging_directories()
        task_dir = self.context.data_dir / "downloads" / "album-task"
        self.assertEqual(len(handle.filenames), 2)
        self.assertTrue(handle.filenames[0].startswith("01-01 - Miles Davis - Blue in Green"))
        self.assertTrue(handle.filenames[1].startswith("01-02 - Miles Davis - Freddie Freeloader"))
        self.assertEqual(
            [path.read_bytes() for path in (task_dir / name for name in handle.filenames)],
            [b"synthetic-flac-data", b"synthetic-flac-data-2"],
        )
        self.assertEqual(handle.plugin_token, result.payload)

        status = await self.plugin.get_status(handle)
        self.assertEqual(status.files_total, 2)
        self.assertEqual(status.files_completed, 2)
        self.assertEqual(status.bytes_downloaded, len(b"synthetic-flac-data") + len(b"synthetic-flac-data-2"))
        materialization = await self.plugin.inspect_materialization(handle)
        self.assertEqual(materialization.state, "completed")
        self.assertEqual(len(materialization.file_paths), 2)
        self.assertTrue(await self.plugin.discard_client_artifacts(handle))
        self.assertFalse(task_dir.exists())

    async def test_album_failure_rolls_back_staged_tracks(self) -> None:
        result = (await self.plugin.search_album("Miles Davis", "Kind of Blue"))[0].plugin
        track = self.api._tracks["track-3"]
        self.api._tracks["track-3"] = FakeTrack(metadata=track.metadata, downloads={})

        with self.assertRaises(plugin_sdk.DownloadFailure) as raised:
            await self.plugin.enqueue(
                plugin_sdk.EnqueueRequest(task_id="failed-album", source=SOURCE, payload=result.payload)
            )

        self.assertEqual(raised.exception.fault, "source")
        self.assertFalse((self.context.data_dir / "downloads" / "failed-album").exists())
        self.assert_no_album_staging_directories()

    async def test_album_cancellation_rolls_back_staged_tracks(self) -> None:
        result = (await self.plugin.search_album("Miles Davis", "Kind of Blue"))[0].plugin
        original_download = self.api.download
        second_track_started = asyncio.Event()

        async def pause_second_track(grant):
            if grant.track_id == "track-3":
                second_track_started.set()
                await asyncio.Future()
            return await original_download(grant)

        self.api.download = pause_second_track
        task = asyncio.create_task(
            self.plugin.enqueue(
                plugin_sdk.EnqueueRequest(task_id="cancelled-album", source=SOURCE, payload=result.payload)
            )
        )
        await second_track_started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

        self.assertFalse((self.context.data_dir / "downloads" / "cancelled-album").exists())
        self.assert_no_album_staging_directories()

    async def test_album_total_size_limit_rolls_back_staged_tracks(self) -> None:
        result = (await self.plugin.search_album("Miles Davis", "Kind of Blue"))[0].plugin
        with patch(
            "plugin.MAX_ALBUM_BYTES", len(b"synthetic-flac-data") + 1
        ), self.assertRaisesRegex(plugin_sdk.DownloadFailure, "1 GiB transfer limit"):
            await self.plugin.enqueue(
                plugin_sdk.EnqueueRequest(task_id="oversized-album", source=SOURCE, payload=result.payload)
            )

        self.assertFalse((self.context.data_dir / "downloads" / "oversized-album").exists())
        self.assert_no_album_staging_directories()

    async def test_enqueue_status_materialization_and_discard_lifecycle(self) -> None:
        result = (await self.plugin.search_track("Miles Davis", "Blue in Green"))[0].plugin
        request = plugin_sdk.EnqueueRequest(
            task_id="task-001",
            source=SOURCE,
            payload=result.payload,
        )

        handle = await self.plugin.enqueue(request)
        path = self.context.data_dir / "downloads" / "task-001" / handle.filenames[0]
        self.assertEqual(path.read_bytes(), b"synthetic-flac-data")
        self.assertEqual(handle.source, SOURCE)
        self.assertEqual(handle.job_name, f"{JOB_PREFIX}task-001")

        status = await self.plugin.get_status(handle)
        self.assertEqual(status.status, "completed")
        self.assertEqual(status.files_completed, 1)
        self.assertEqual(status.bytes_downloaded, len(b"synthetic-flac-data"))
        self.assertEqual(status.succeeded_filenames, [handle.filenames[0]])

        materialization = await self.plugin.inspect_materialization(handle)
        self.assertEqual(materialization.state, "completed")
        self.assertEqual(materialization.file_paths, [str(path)])
        self.assertEqual(materialization.workspace_path, str(path.parent))
        self.assertTrue(await self.plugin.discard_client_artifacts(handle))
        self.assertFalse(path.exists())

    async def test_provider_denial_is_a_source_failure_and_writes_nothing(self) -> None:
        result = (await self.plugin.search_track("Miles Davis", "So What"))[0].plugin
        request = plugin_sdk.EnqueueRequest(
            task_id="denied-task",
            source=SOURCE,
            payload=result.payload,
        )

        with self.assertRaises(plugin_sdk.DownloadFailure) as raised:
            await self.plugin.enqueue(request)

        self.assertEqual(raised.exception.fault, "source")
        self.assertFalse((self.context.data_dir / "downloads" / "denied-task").exists())

    async def test_task_id_traversal_is_rejected(self) -> None:
        result = (await self.plugin.search_track("Miles Davis", "Blue in Green"))[0].plugin
        request = plugin_sdk.EnqueueRequest(
            task_id="../outside",
            source=SOURCE,
            payload=result.payload,
        )

        with self.assertRaises(plugin_sdk.DownloadFailure) as raised:
            await self.plugin.enqueue(request)

        self.assertEqual(raised.exception.fault, "local")
        self.assertFalse((Path(self.temp_dir.name).parent / "outside").exists())

    async def test_missing_local_artifact_is_reported_as_local_failure(self) -> None:
        handle = plugin_sdk.TaskHandle(
            source=SOURCE,
            filenames=["track-1.flac.fake-audio"],
            job_name=f"{JOB_PREFIX}missing-task",
        )

        with self.assertRaises(plugin_sdk.DownloadFailure) as raised:
            await self.plugin.get_status(handle)

        self.assertEqual(raised.exception.fault, "local")

    async def test_manifest_declares_the_expected_v2_capabilities(self) -> None:
        with (Path(__file__).parents[1] / "plugin.toml").open("rb") as manifest_file:
            manifest = tomllib.load(manifest_file)
        plugin = manifest["plugin"]

        self.assertEqual(plugin["api_version"], 2)
        self.assertEqual(plugin["name"], "qobuz")
        self.assertEqual(plugin["version"], "0.3.0")
        self.assertEqual(plugin["entrypoint"], "plugin:QobuzPlugin")
        self.assertEqual(set(plugin["capabilities"]), {"indexer", "download_client"})
        self.assertEqual(SOURCE, "plugin:qobuz")
        self.assertEqual(manifest["capability"][0]["display_name"], "Qobuz")
        self.assertEqual(manifest["capability"][1]["target_source"], SOURCE)
        settings = {setting["key"]: setting for setting in manifest["settings"]}
        self.assertNotIn("auth_mode", settings)
        self.assertNotIn("username", settings)
        self.assertNotIn("password", settings)
        self.assertIn("user_id", settings)
        self.assertTrue(settings["auth_token"]["secret"])
        self.assertEqual(settings["audio_quality"]["key"], "audio_quality")


if __name__ == "__main__":
    unittest.main()
