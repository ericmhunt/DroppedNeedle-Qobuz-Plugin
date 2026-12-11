from __future__ import annotations

import json
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from types import SimpleNamespace

from tests.fakes import plugin_sdk

# The host supplies this module at runtime; unit tests use the same-shaped local stand-in.
sys.modules["droppedneedle_plugin"] = plugin_sdk

from plugin import JOB_PREFIX, SOURCE, QobuzPlugin
from tests.fakes.fake_qobuz_api import sample_fake_qobuz_api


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
        self.assertEqual(await self.plugin.search_album("Miles Davis", "Kind of Blue"), [])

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
        self.assertEqual(plugin["version"], "0.2.2")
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
