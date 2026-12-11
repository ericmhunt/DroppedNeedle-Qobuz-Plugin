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
                message=(
                    "Enter either a Qobuz username and password, or a user ID and auth token. "
                    "Leave the other login fields blank."
                ),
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
        return []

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
        quality = payload.get("quality")
        if not isinstance(track_id, str) or not track_id or not isinstance(quality, str):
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
