"""Minimal test-only stand-in for DroppedNeedle's Python SDK dataclasses."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class ServiceStatus:
    status: str = "ok"
    message: str = ""


@dataclass
class PluginSearchResult:
    title: str = ""
    size_bytes: int = 0
    score: float = 0.0
    quality_tier: str = ""
    files: list = field(default_factory=list)
    payload: str = ""


@dataclass
class IndexerResult:
    source: str = ""
    plugin: PluginSearchResult | None = None


@dataclass
class EnqueueRequest:
    task_id: str
    source: str
    files: list = field(default_factory=list)
    payload: str = ""
    job_name: str | None = None
    download_type: str = "album"


@dataclass
class TaskHandle:
    source: str = ""
    filenames: list = field(default_factory=list)
    job_name: str = ""
    plugin_token: str = ""


@dataclass
class DownloadTaskStatus:
    task_id: str = ""
    status: str = ""
    files_total: int = 0
    files_completed: int = 0
    files_failed: int = 0
    bytes_total: int = 0
    bytes_downloaded: int = 0
    progress_percent: float = 0.0
    error: str | None = None
    succeeded_filenames: list = field(default_factory=list)
    has_active_transfer: bool = False


@dataclass
class DownloadMaterialization:
    state: str = "missing"
    workspace_path: str = ""
    file_paths: list = field(default_factory=list)
    mount_healthy: bool = True


class DownloadFailure(Exception):
    def __init__(self, message: str, fault: str = "unknown") -> None:
        super().__init__(message)
        self.fault = fault


class ScoringHelper:
    @staticmethod
    def track_match(artist: str, track: str, candidate: str) -> float:
        wanted = set(f"{artist} {track}".casefold().split())
        available = set(candidate.casefold().split())
        return len(wanted & available) / len(wanted) if wanted else 0.0
