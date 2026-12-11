"""DroppedNeedle indexer/download client backed by a direct Qobuz API adapter."""

from __future__ import annotations

import asyncio
import json
import os
import re
import uuid
from pathlib import Path
from typing import Any

from droppedneedle_plugin import (
    DownloadFailure,
    DownloadMaterialization,
    DownloadTaskStatus,
    EnqueueRequest,
    IndexerResult,
    PluginSearchResult,
    ServiceStatus,
    TaskHandle,
)

from qobuz_api import (
    MAX_ALBUM_BYTES,
    MAX_ALBUM_TRACKS,
    MAX_TRACK_BYTES,
    Album,
    DownloadNotAuthorized,
    QobuzAPI,
    QobuzAPIError,
    QobuzHTTPAPI,
    Track,
    TrackNotFound,
)

SOURCE = "plugin:qobuz"
PAYLOAD_QUALITY = "flac24_max"
JOB_PREFIX = "qobuz-"
ALBUM_ENQUEUE_TIMEOUT_SECONDS = 110.0
_TASK_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}\Z")


class QobuzPlugin:
    """A DroppedNeedle indexer and download client backed by Qobuz."""

    def __init__(self, context: Any, api: QobuzAPI | None = None) -> None:
        self.ctx = context
        self.api = api if api is not None else QobuzHTTPAPI(context)
        self._enqueue_lock = asyncio.Lock()

    @property
    def client_name(self) -> str:
        return SOURCE

    @property
    def indexer_name(self) -> str:
        return SOURCE

    def is_configured(self) -> bool:
        return self.api.is_configured()

    async def health_check(self) -> ServiceStatus:
        if not self.is_configured():
            return ServiceStatus(
                status="error",
                message="Enter both a Qobuz user ID and auth token.",
            )
        try:
            await self.api.check_connection()
        except QobuzAPIError as exc:
            return ServiceStatus(status="error", message=str(exc))
        return ServiceStatus(status="ok", message="Qobuz account is authenticated.")

    async def search_album(
        self,
        artist_name: str,
        album_title: str,
        year: int | None = None,
        track_count: int | None = None,
        *,
        timeout: float = 30.0,
    ) -> list[IndexerResult]:
        query = " ".join(
            part.strip()
            for part in (artist_name or "", album_title or "")
            if part and part.strip()
        )
        if not query:
            return []

        try:
            async with asyncio.timeout(timeout):
                albums = await self.api.search_albums(query, limit=30)
        except (TimeoutError, QobuzAPIError) as exc:
            self.ctx.logger.warning("Qobuz album search failed: %s", exc)
            return []

        results: list[IndexerResult] = []
        for album in albums:
            score = self._score_album(artist_name, album_title, year, track_count, album)
            payload = json.dumps(
                {
                    "album_id": album.id,
                    "quality": self._quality(),
                    "artist": album.artist,
                    "title": album.title,
                    "year": album.year,
                    "track_count": album.tracks_count,
                },
                separators=(",", ":"),
            )
            display_title = f"{album.artist} - {album.title}".strip(" -")
            if album.year:
                display_title += f" ({album.year})"
            if album.version and album.version.casefold() not in album.title.casefold():
                display_title += f" [{album.version}]"
            results.append(
                IndexerResult(
                    source=SOURCE,
                    plugin=PluginSearchResult(
                        title=display_title,
                        size_bytes=0,
                        score=score,
                        payload=payload,
                    ),
                )
            )
        return results

    async def search_track(
        self,
        artist_name: str,
        track_title: str,
        album_title: str | None = None,
        duration_seconds: int | None = None,
        *,
        timeout: float = 30.0,
    ) -> list[IndexerResult]:
        query = " ".join(
            part.strip()
            for part in (artist_name or "", track_title or "", album_title or "")
            if part and part.strip()
        )
        if not query:
            return []

        try:
            async with asyncio.timeout(timeout):
                tracks = await self.api.search_tracks(query, limit=20)
        except (TimeoutError, QobuzAPIError) as exc:
            self.ctx.logger.warning("Qobuz track search failed: %s", exc)
            return []

        results: list[IndexerResult] = []
        for track in tracks:
            score = self._score_track(artist_name, track_title, track)
            payload = json.dumps(
                {
                    "track_id": track.id,
                    "quality": self._quality(),
                    "artist": track.artist,
                    "title": track.title,
                    "album": track.album,
                },
                separators=(",", ":"),
            )
            title = f"{track.artist} - {track.title} ({track.album})"
            results.append(
                IndexerResult(
                    source=SOURCE,
                    plugin=PluginSearchResult(
                        title=title,
                        size_bytes=0,
                        score=score,
                        payload=payload,
                    ),
                )
            )
        return results

    @staticmethod
    def _score_album(
        artist_name: str,
        album_title: str,
        year: int | None,
        track_count: int | None,
        album: Album,
    ) -> float:
        wanted_title = set(re.findall(r"[\w]+", (album_title or "").casefold()))
        candidate_title = set(re.findall(r"[\w]+", album.title.casefold()))
        wanted_artist = set(re.findall(r"[\w]+", (artist_name or "").casefold()))
        candidate_artist = set(re.findall(r"[\w]+", album.artist.casefold()))

        components = []
        if wanted_title:
            components.append(len(wanted_title & candidate_title) / len(wanted_title))
        if wanted_artist:
            components.append(len(wanted_artist & candidate_artist) / len(wanted_artist))
        score = sum(components) / len(components) if components else 0.0
        if year and album.year == year:
            score += 0.05
        if track_count and album.tracks_count == track_count:
            score += 0.02
        return min(score, 1.0)

    def _score_track(self, artist_name: str, track_title: str, track: Track) -> float:
        scoring = getattr(self.ctx, "scoring", None)
        if scoring is not None and hasattr(scoring, "track_match"):
            return float(
                scoring.track_match(
                    artist_name or "",
                    track_title or "",
                    f"{track.artist} {track.title}",
                )
            )
        wanted = f"{artist_name or ''} {track_title or ''}".casefold().split()
        candidate = f"{track.artist} {track.title}".casefold()
        return sum(word in candidate for word in wanted) / len(wanted) if wanted else 0.0

    async def enqueue(self, request: EnqueueRequest) -> TaskHandle:
        task_id = str(request.task_id or "")
        if not _TASK_ID.fullmatch(task_id):
            raise DownloadFailure("invalid task identifier", fault="local")

        try:
            payload = json.loads(request.payload or "")
        except (TypeError, ValueError) as exc:
            raise DownloadFailure("search result payload is invalid", fault="source") from exc
        if not isinstance(payload, dict):
            raise DownloadFailure("search result payload is invalid", fault="source")

        track_id = payload.get("track_id")
        album_id = payload.get("album_id")
        quality = payload.get("quality")
        if not isinstance(quality, str) or not quality:
            raise DownloadFailure("search result does not identify a Qobuz quality", fault="source")
        if album_id is not None:
            if track_id is not None or not isinstance(album_id, str):
                raise DownloadFailure("search result has an invalid Qobuz album identifier", fault="source")
            clean_album_id = album_id.strip()
            if (
                not clean_album_id
                or len(clean_album_id) > 128
                or any(ord(char) < 32 for char in clean_album_id)
            ):
                raise DownloadFailure("search result has an invalid Qobuz album identifier", fault="source")
            async with self._enqueue_lock:
                return await self._enqueue_album(task_id, clean_album_id, quality, request.payload)
        if not isinstance(track_id, str) or not track_id:
            raise DownloadFailure("search result does not identify a Qobuz track", fault="source")

        async with self._enqueue_lock:
            try:
                grant = await self.api.request_download(track_id, quality)
                content = await self.api.download(grant)
            except (DownloadNotAuthorized, TrackNotFound, QobuzAPIError) as exc:
                raise DownloadFailure(str(exc), fault="source") from exc

            if grant.track_id != track_id or (grant.size_bytes > 0 and len(content) != grant.size_bytes):
                raise DownloadFailure("Qobuz returned an inconsistent download response", fault="source")

            filename = self._filename_for_track(grant.filename, payload)
            task_dir = self._task_directory(task_id, create=True)
            destination = task_dir / filename
            temporary = task_dir / f".stage-{uuid.uuid4().hex}.part"
            if destination.exists() or destination.is_symlink():
                raise DownloadFailure("task artifact already exists", fault="local")

            try:
                with temporary.open("xb") as staged:
                    staged.write(content)
                    staged.flush()
                    os.fsync(staged.fileno())
                temporary.replace(destination)
            except OSError as exc:
                raise DownloadFailure(f"could not stage the Qobuz track: {exc}", fault="local") from exc
            finally:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError as exc:
                    self.ctx.logger.warning("could not remove Qobuz staging file: %s", exc)

        return TaskHandle(
            source=SOURCE,
            filenames=[filename],
            job_name=f"{JOB_PREFIX}{task_id}",
            plugin_token=request.payload,
        )

    async def _enqueue_album(
        self, task_id: str, album_id: str, quality: str, payload_token: str
    ) -> TaskHandle:
        staged_filenames: list[str] = []
        stage_dir: Path | None = None
        task_dir: Path | None = None
        stage_created = False
        published = False
        succeeded = False
        loop = asyncio.get_running_loop()
        deadline = loop.time() + ALBUM_ENQUEUE_TIMEOUT_SECONDS
        try:
            async with asyncio.timeout(ALBUM_ENQUEUE_TIMEOUT_SECONDS):
                album = await self.api.get_album(album_id)
                if not album.tracks:
                    raise DownloadFailure("Qobuz album has no downloadable tracks", fault="source")
                if len(album.tracks) > MAX_ALBUM_TRACKS:
                    raise DownloadFailure(
                        f"Qobuz album exceeds the plugin's {MAX_ALBUM_TRACKS}-track limit",
                        fault="source",
                    )
                if album.tracks_count and album.tracks_count != len(album.tracks):
                    raise DownloadFailure("Qobuz returned an incomplete album track listing", fault="source")

                downloads = self._downloads_directory(create=True)
                task_dir = self._task_directory(task_id, create=False)
                if task_dir.exists() or task_dir.is_symlink():
                    raise DownloadFailure("task artifact already exists", fault="local")

                # The host can only see the task directory after the entire album is ready.
                stage_dir = downloads / f".stage-qobuz-{task_id}-{uuid.uuid4().hex}"
                try:
                    stage_dir.mkdir(mode=0o700)
                    stage_created = True
                except OSError as exc:
                    raise DownloadFailure(f"could not create Qobuz staging directory: {exc}", fault="local") from exc

                used_filenames: set[str] = set()
                total_bytes = 0
                for index, track in enumerate(album.tracks, start=1):
                    if track.streamable is False:
                        raise DownloadFailure(
                            f"Qobuz does not allow access to '{track.title}'", fault="source"
                        )
                    grant = await self.api.request_download(track.id, quality)
                    content = await self.api.download(grant)
                    if (
                        grant.track_id != track.id
                        or not isinstance(content, bytes)
                        or not content
                        or (grant.size_bytes > 0 and len(content) != grant.size_bytes)
                    ):
                        raise DownloadFailure(
                            "Qobuz returned an inconsistent track download response", fault="source"
                        )
                    if len(content) > MAX_TRACK_BYTES:
                        raise DownloadFailure(
                            "Qobuz track exceeds the plugin's 512 MiB transfer limit", fault="source"
                        )
                    total_bytes += len(content)
                    if total_bytes > MAX_ALBUM_BYTES:
                        raise DownloadFailure(
                            "Qobuz album exceeds the plugin's 1 GiB transfer limit", fault="source"
                        )

                    filename = self._filename_for_album_track(grant.filename, album, track, index)
                    if filename in used_filenames:
                        raise DownloadFailure("Qobuz album contains colliding track filenames", fault="source")
                    used_filenames.add(filename)
                    staged_filenames.append(filename)
                    staged_path = stage_dir / filename
                    try:
                        with staged_path.open("xb") as staged_file:
                            staged_file.write(content)
                            staged_file.flush()
                            os.fsync(staged_file.fileno())
                    except OSError as exc:
                        raise DownloadFailure(
                            f"could not stage the Qobuz album track: {exc}", fault="local"
                        ) from exc
                    # The injected HTTP helper buffers each response; release it before the next track.
                    del content

                if loop.time() >= deadline:
                    raise TimeoutError
                handle = TaskHandle(
                    source=SOURCE,
                    filenames=staged_filenames,
                    job_name=f"{JOB_PREFIX}{task_id}",
                    plugin_token=payload_token,
                )
                try:
                    stage_dir.rename(task_dir)
                except OSError as exc:
                    raise DownloadFailure(f"could not publish Qobuz album files: {exc}", fault="local") from exc
                published = True
                succeeded = True
                return handle
        except TimeoutError as exc:
            raise DownloadFailure("Qobuz album download exceeded the 110-second time limit", fault="source") from exc
        except QobuzAPIError as exc:
            raise DownloadFailure(str(exc), fault="source") from exc
        finally:
            if not succeeded:
                cleanup_dir = task_dir if published else stage_dir
                if cleanup_dir is not None and (published or stage_created):
                    for filename in staged_filenames:
                        try:
                            (cleanup_dir / filename).unlink(missing_ok=True)
                        except OSError as exc:
                            self.ctx.logger.warning("could not remove partial Qobuz album artifact: %s", exc)
                    try:
                        cleanup_dir.rmdir()
                    except OSError as exc:
                        self.ctx.logger.warning("could not remove Qobuz album staging directory: %s", exc)

    def _filename_for_album_track(
        self, provider_filename: str, album: Album, track: Track, index: int
    ) -> str:
        if not isinstance(provider_filename, str):
            raise DownloadFailure("Qobuz returned an invalid track filename", fault="source")
        extension = Path(provider_filename).suffix
        if not re.fullmatch(r"\.[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*", extension):
            raise DownloadFailure("Qobuz returned an invalid track filename", fault="source")

        disc_number = track.disc_number if track.disc_number and track.disc_number <= 9999 else 1
        track_number = track.track_number if track.track_number and track.track_number <= 9999 else index
        artist = (track.artist or album.artist).strip()
        title = track.title.strip()
        stem = f"{disc_number:02d}-{track_number:02d} - " + " - ".join(
            part for part in (artist, title) if part
        )
        stem = "".join(
            "_" if char in '/\\<>:\"|?*' or ord(char) < 32 else char for char in stem
        )
        stem = " ".join(stem.split())[:180].rstrip(" .")
        if not stem:
            stem = f"{disc_number:02d}-{track_number:02d} - {album.title[:120]}"
        return self._safe_filename(f"{stem}{extension}")

    async def get_status(self, handle: TaskHandle) -> DownloadTaskStatus:
        task_id = self._task_id_from_handle(handle)
        paths = self._files_for_handle(handle, task_id)
        if not paths:
            raise DownloadFailure("Qobuz task artifact is missing", fault="local")

        try:
            sizes = [path.stat().st_size for path in paths]
        except OSError as exc:
            raise DownloadFailure(f"could not inspect Qobuz artifacts: {exc}", fault="local") from exc
        total_bytes = sum(sizes)
        return DownloadTaskStatus(
            task_id=task_id,
            status="completed",
            files_total=len(paths),
            files_completed=len(paths),
            bytes_total=total_bytes,
            bytes_downloaded=total_bytes,
            progress_percent=100.0,
            succeeded_filenames=[path.name for path in paths],
        )

    async def inspect_materialization(self, handle: TaskHandle) -> DownloadMaterialization:
        try:
            task_id = self._task_id_from_handle(handle)
            paths = self._files_for_handle(handle, task_id)
        except DownloadFailure:
            return DownloadMaterialization(state="missing")
        if not paths:
            return DownloadMaterialization(state="missing")
        return DownloadMaterialization(
            state="completed",
            workspace_path=str(paths[0].parent),
            file_paths=[str(path) for path in paths],
            mount_healthy=True,
        )

    async def discard_client_artifacts(self, handle: TaskHandle) -> bool:
        try:
            task_id = self._task_id_from_handle(handle)
            paths = self._files_for_handle(handle, task_id)
        except DownloadFailure:
            return False
        if not paths:
            return False

        try:
            for path in paths:
                path.unlink()
            paths[0].parent.rmdir()
        except OSError as exc:
            self.ctx.logger.warning("could not remove Qobuz task artifacts: %s", exc)
            return False
        return True

    async def abort(self, handle: TaskHandle) -> bool:
        # Enqueue finishes the transfer before returning; nothing remains active to abort.
        return False

    @staticmethod
    def _task_id_from_handle(handle: TaskHandle) -> str:
        job_name = str(getattr(handle, "job_name", "") or "")
        if not job_name.startswith(JOB_PREFIX):
            raise DownloadFailure("task handle is not from this Qobuz plugin", fault="unknown")
        task_id = job_name[len(JOB_PREFIX) :]
        if not _TASK_ID.fullmatch(task_id):
            raise DownloadFailure("task handle has an invalid identifier", fault="unknown")
        return task_id

    def _quality(self) -> str:
        raw = getattr(self.ctx, "settings", {}).get("audio_quality", PAYLOAD_QUALITY)
        quality = raw.strip().casefold() if isinstance(raw, str) else PAYLOAD_QUALITY
        return quality if quality in {"flac24_max", "flac24", "flac16", "mp3_320"} else PAYLOAD_QUALITY

    @classmethod
    def _filename_for_track(cls, provider_filename: str, payload: dict[str, Any]) -> str:
        extension = Path(provider_filename).suffix
        if not extension:
            return cls._safe_filename(provider_filename)
        artist = str(payload.get("artist") or "").strip()
        title = str(payload.get("title") or "").strip()
        stem = " - ".join(part for part in (artist, title) if part)
        if not stem:
            return cls._safe_filename(provider_filename)
        stem = "".join(
            "_" if char in '/\\<>:\"|?*' or ord(char) < 32 else char for char in stem
        )
        stem = " ".join(stem.split())[:170].rstrip(" .")
        return cls._safe_filename(f"{stem}{extension}")

    @staticmethod
    def _safe_filename(filename: str) -> str:
        if (
            not isinstance(filename, str)
            or not filename
            or len(filename) > 220
            or filename in {".", ".."}
            or Path(filename).name != filename
            or "/" in filename
            or "\\" in filename
            or any(ord(char) < 32 for char in filename)
        ):
            raise DownloadFailure("Qobuz returned an unsafe filename", fault="source")
        return filename

    def _downloads_directory(self, *, create: bool) -> Path:
        try:
            data_dir = Path(self.ctx.data_dir).resolve()
            if create:
                data_dir.mkdir(parents=True, exist_ok=True)
            if not data_dir.is_dir():
                raise OSError("plugin data directory is unavailable")
            downloads = data_dir / "downloads"
            if downloads.is_symlink():
                raise OSError("Qobuz download directory must not be a symlink")
            if create:
                downloads.mkdir(exist_ok=True)
            if not downloads.exists():
                return downloads
            if not downloads.is_dir() or downloads.resolve() != downloads:
                raise OSError("Qobuz download directory is not a plain directory")
            return downloads
        except OSError as exc:
            raise DownloadFailure(f"local Qobuz storage is unavailable: {exc}", fault="local") from exc

    def _task_directory(self, task_id: str, *, create: bool) -> Path:
        if not _TASK_ID.fullmatch(task_id):
            raise DownloadFailure("invalid task identifier", fault="local")
        downloads = self._downloads_directory(create=create)
        task_dir = downloads / task_id
        if task_dir.is_symlink():
            raise DownloadFailure("Qobuz task directory must not be a symlink", fault="local")
        if create:
            try:
                task_dir.mkdir(exist_ok=True)
            except OSError as exc:
                raise DownloadFailure(f"could not create task directory: {exc}", fault="local") from exc
        if not task_dir.exists():
            return task_dir
        if not task_dir.is_dir() or task_dir.resolve().parent != downloads:
            raise DownloadFailure("Qobuz task directory is not a plain child of plugin storage", fault="local")
        return task_dir

    def _files_for_handle(self, handle: TaskHandle, task_id: str) -> list[Path]:
        task_dir = self._task_directory(task_id, create=False)
        if not task_dir.is_dir() or task_dir.is_symlink():
            return []
        filenames = getattr(handle, "filenames", None) or []
        paths: list[Path] = []
        for raw_filename in filenames:
            try:
                filename = self._safe_filename(raw_filename)
            except DownloadFailure:
                continue
            path = task_dir / filename
            if path.is_symlink():
                raise DownloadFailure("task artifact must not be a symlink", fault="local")
            if path.is_file() and path.resolve().parent == task_dir:
                paths.append(path.resolve())
        return paths
