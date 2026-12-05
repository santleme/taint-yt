from __future__ import annotations

import tempfile
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

from taint_yt.models import VideoMetadata


@dataclass(frozen=True, slots=True)
class SubtitleTrack:
    language: str
    origin: str
    path: Path


class YouTubeSource:
    """yt-dlp adapter for search, metadata, and caption-track acquisition."""

    @property
    def revision(self) -> str:
        try:
            return version("yt-dlp")
        except PackageNotFoundError:
            return "not-installed"

    def search(self, query: str, *, limit: int) -> list[VideoMetadata]:
        if limit < 1:
            raise ValueError("limit must be positive")
        ydl_class = _youtube_dl()
        options = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "extract_flat": "in_playlist",
            "ignoreerrors": True,
        }
        with ydl_class(options) as ydl:
            result = ydl.extract_info(f"ytsearch{limit}:{query}", download=False)
        entries = (result or {}).get("entries") or []
        videos: list[VideoMetadata] = []
        seen: set[str] = set()
        for entry in entries:
            if not entry:
                continue
            source_video_id = str(entry.get("id") or "").strip()
            if not source_video_id or source_video_id in seen:
                continue
            seen.add(source_video_id)
            videos.append(_to_video_metadata(entry, source_video_id=source_video_id))
        return videos

    def metadata(self, source_video_id: str) -> VideoMetadata:
        ydl_class = _youtube_dl()
        options = {"quiet": True, "no_warnings": True, "skip_download": True}
        with ydl_class(options) as ydl:
            info = ydl.extract_info(_watch_url(source_video_id), download=False)
        if not info:
            raise RuntimeError(f"yt-dlp returned no metadata for {source_video_id}")
        return _to_video_metadata(info, source_video_id=source_video_id)

    def download_captions(
        self,
        video: VideoMetadata,
        *,
        languages: list[str],
        staging_root: str | Path,
    ) -> list[SubtitleTrack]:
        if not languages:
            return []
        selected = _select_caption_tracks(
            video.manual_caption_languages,
            video.automatic_caption_languages,
            languages,
        )
        if not selected:
            return []

        root = Path(staging_root)
        root.mkdir(parents=True, exist_ok=True)
        tracks: list[SubtitleTrack] = []
        for language, origin in selected:
            with tempfile.TemporaryDirectory(prefix="captions-", dir=root) as temp_dir:
                output_template = str(Path(temp_dir) / f"{video.source_video_id}.{language}.%(ext)s")
                options = {
                    "quiet": True,
                    "no_warnings": True,
                    "skip_download": True,
                    "writesubtitles": origin == "manual",
                    "writeautomaticsub": origin == "automatic",
                    "subtitleslangs": [language],
                    "subtitlesformat": "vtt",
                    "outtmpl": output_template,
                    "ignoreerrors": False,
                }
                ydl_class = _youtube_dl()
                with ydl_class(options) as ydl:
                    ydl.download([_watch_url(video.source_video_id)])
                matching_files = sorted(Path(temp_dir).glob(f"{video.source_video_id}.{language}.*"))
                if not matching_files:
                    matching_files = sorted(Path(temp_dir).glob(f"{video.source_video_id}.*"))
                caption_path = next(
                    (path for path in matching_files if path.suffix.lower() == ".vtt"),
                    None,
                )
                if caption_path is None:
                    continue
                # Copy the file out of TemporaryDirectory; the caller owns the staging lifecycle.
                retained_path = root / f"{video.source_video_id}.{language}.{caption_path.suffix.lstrip('.')}"
                retained_path.write_bytes(caption_path.read_bytes())
                tracks.append(SubtitleTrack(language=language, origin=origin, path=retained_path))
        return tracks

def _youtube_dl() -> Any:
    try:
        from yt_dlp import YoutubeDL
    except ImportError as error:
        raise RuntimeError("Install the media extra with `pip install -e '.[media]'`.") from error
    return YoutubeDL


def _watch_url(source_video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={source_video_id}"


def _to_video_metadata(info: dict[str, Any], *, source_video_id: str) -> VideoMetadata:
    webpage_url = info.get("webpage_url") or info.get("original_url") or _watch_url(source_video_id)
    return VideoMetadata(
        source_video_id=source_video_id,
        canonical_url=str(webpage_url),
        title=str(info.get("title") or source_video_id),
        description=str(info.get("description") or ""),
        duration_seconds=_number_or_none(info.get("duration")),
        channel_id=_string_or_none(info.get("channel_id") or info.get("uploader_id")),
        channel_name=_string_or_none(info.get("channel") or info.get("uploader")),
        upload_date=_string_or_none(info.get("upload_date")),
        language=_string_or_none(info.get("language")),
        manual_caption_languages=sorted((info.get("subtitles") or {}).keys()),
        automatic_caption_languages=sorted((info.get("automatic_captions") or {}).keys()),
    )


def _number_or_none(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _string_or_none(value: Any) -> str | None:
    return str(value) if value is not None else None


def _select_caption_tracks(
    manual: list[str],
    automatic: list[str],
    requested_languages: list[str],
) -> list[tuple[str, str]]:
    selected: list[tuple[str, str]] = []
    used: set[str] = set()
    for requested in requested_languages:
        manual_match = _matching_language(manual, requested)
        automatic_match = _matching_language(automatic, requested)
        language = manual_match or automatic_match
        if language and language not in used:
            selected.append((language, "manual" if manual_match else "automatic"))
            used.add(language)
    return selected


def _matching_language(available: list[str], requested: str) -> str | None:
    exact = [language for language in available if language.casefold() == requested.casefold()]
    if exact:
        return exact[0]
    regional = [
        language
        for language in available
        if language.casefold().startswith(f"{requested.casefold()}-")
    ]
    if regional:
        return sorted(regional)[0]
    return None
