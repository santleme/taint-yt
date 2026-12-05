import sys
import types

import pytest
from conftest import FakeFetcher, ok, text

from motor_dataset.research.compliance import ComplianceChecker
from motor_dataset.research.http import Response
from motor_dataset.research.sources import SourceError
from motor_dataset.research.video import (
    FALLBACK_SOURCE,
    MAX_VTT_BYTES,
    VideoMetadataProvider,
    caption_intervals,
    parse_vtt,
    spaced_windows,
)

PAGE = "https://videos.exemplo.org/v/1"
CAPTION = "https://cdn.exemplo.org/1.pt.vtt"
VTT = "WEBVTT\n\n00:00:50.000 --> 00:00:52.000 align:start\n<c>um gato</c> &amp; outro\n\n00:03:00.000 --> 00:03:01.000\nnada\n"


def info(**extra):
    return {
        "title": "Título",
        "description": "desc",
        "duration": 200,
        "formats": [{"width": 640, "height": 360}, {"width": 1920, "height": 1080}],
        "subtitles": {"pt-BR": [{"ext": "json3", "url": CAPTION + "x"}, {"ext": "vtt", "url": CAPTION}]},
        **extra,
    }


@pytest.fixture
def ytdlp(monkeypatch):
    """Módulo ``yt_dlp`` falso: respostas por alvo e registro das chamadas."""
    state = types.SimpleNamespace(results={}, calls=[], options=[])

    class FakeYoutubeDL:
        def __init__(self, options):
            state.options.append(options)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, target, download=True, process=True):
            assert download is False and process is False
            state.calls.append(target)
            result = state.results[target]
            if isinstance(result, Exception):
                raise result
            return result

    monkeypatch.setitem(sys.modules, "yt_dlp", types.SimpleNamespace(YoutubeDL=FakeYoutubeDL))
    return state


def make(routes=None, **options):
    fetcher = FakeFetcher({PAGE: ok("text/html"), CAPTION: Response(200, {"content-type": "text/vtt"}, VTT.encode())})
    fetcher.routes.update(routes or {})
    options.setdefault("urls", (PAGE,))
    return VideoMetadataProvider(ComplianceChecker(fetcher, min_delay_s=0), **options), fetcher


def test_metadata_and_caption_segments(ytdlp):
    ytdlp.results[PAGE] = info()
    provider, _ = make()
    (found,) = provider.search("Gato", "video", 5)
    assert (found.url, found.duration_s, found.width, found.height) == (PAGE, 200.0, 1920, 1080)
    assert found.caption_languages == ("pt-BR",)
    assert found.segments == ((45.0, 57.0, "legenda:pt-BR:manual"),)
    assert ytdlp.options[0]["skip_download"] is True and ytdlp.options[0]["extract_flat"]
    provider.search("cachorro", "video", 5)
    assert ytdlp.calls == [PAGE]  # metadados em cache entre consultas


def test_other_modalities_are_ignored(ytdlp):
    provider, fetcher = make()
    assert provider.search("gato", "text", 5) == [] and not fetcher.calls and not ytdlp.calls


@pytest.mark.parametrize(
    "routes",
    [
        {"https://videos.exemplo.org/robots.txt": text("User-agent: *\nDisallow: /v/")},
        {PAGE: ok("text/html", tdm_reservation="1")},
        {PAGE: Response(404)},
    ],
)
def test_page_refused_before_ytdlp(ytdlp, routes):
    provider, _ = make(routes)
    assert provider.search("gato", "video", 5) == []
    assert ytdlp.calls == [] and provider.skipped[0][0] == PAGE


@pytest.mark.parametrize(
    "routes",
    [
        {"https://cdn.exemplo.org/robots.txt": text("User-agent: *\nDisallow: /")},
        {CAPTION: Response(200, {"content-type": "text/vtt"}, b"x" * (MAX_VTT_BYTES + 1))},
        {CAPTION: Response(302, {})},
    ],
)
def test_unusable_captions_fall_back(ytdlp, routes):
    ytdlp.results[PAGE] = info()
    provider, fetcher = make(routes)
    (found,) = provider.search("gato", "video", 5)
    assert {segment[2] for segment in found.segments} == {FALLBACK_SOURCE}
    if "https://cdn.exemplo.org/robots.txt" in routes:
        assert ("GET", CAPTION) not in fetcher.calls


@pytest.mark.parametrize("duration", [float("nan"), float("inf"), -1, 10**400, "200", True, None])
def test_hostile_metadata(ytdlp, duration):
    ytdlp.results[PAGE] = info(
        duration=duration,
        title="a\ud800" + "b" * 10_000,
        description={"x": 1},
        license=7,
        formats=[None, {"width": float("nan"), "height": 10**30}],
        subtitles={"../x": [], 3: [], "pt": "vtt", "en": [None, {"ext": "vtt", "url": "file:///etc/passwd"}]},
        automatic_captions=["pt"],
        webpage_url="http://127.0.0.1/",
    )
    provider, _ = make()
    (found,) = provider.search("gato", "video", 5)
    assert found.url == PAGE and found.duration_s is None and found.segments == ()
    assert (found.width, found.height, found.license, found.snippet) == (None, None, None, "")
    assert len(found.title) == 500 and found.caption_languages == ()


def test_search_prefix_checks_each_result(ytdlp):
    blocked = "https://fechado.exemplo.org/v"
    ytdlp.results["ytsearch3:gato"] = {
        "_type": "playlist",
        "entries": iter([None, {"url": "abc"}, {"url": blocked}, {"url": PAGE}]),
    }
    ytdlp.results[PAGE] = info(subtitles={})
    provider, _ = make(urls=(), search_prefix="ytsearch")
    # o limite vale para as entradas consumidas da busca
    assert provider.search("gato", "video", 3) == []
    ytdlp.results["ytsearch5:gato"] = {"entries": [{"url": blocked}, {"url": PAGE}]}
    assert [c.url for c in provider.search("gato", "video", 5)] == [PAGE]
    assert blocked not in ytdlp.calls


def test_ytdlp_failures(ytdlp):
    ytdlp.results[PAGE] = RuntimeError("boom")
    provider, _ = make()
    assert provider.search("gato", "video", 5) == [] and "boom" in provider.skipped[0][1]
    ytdlp.results["ytsearch5:gato"] = RuntimeError("boom")
    provider, _ = make(urls=(), search_prefix="ytsearch")
    with pytest.raises(SourceError, match="busca"):
        provider.search("gato", "video", 5)


def test_redirecting_extractor_result_is_not_followed(ytdlp):
    ytdlp.results[PAGE] = {"_type": "url", "url": "http://127.0.0.1/"}
    provider, _ = make()
    assert provider.search("gato", "video", 5) == [] and ytdlp.calls == [PAGE]


def test_missing_ytdlp(monkeypatch):
    monkeypatch.setitem(sys.modules, "yt_dlp", None)
    provider, fetcher = make()
    with pytest.raises(SourceError, match=r"motor-dataset\[video\]"):
        provider.search("gato", "video", 1)
    assert not fetcher.calls


def test_constructor_validation():
    checker = ComplianceChecker(FakeFetcher())
    for bad in ({}, {"search_prefix": "https://x"}, {"urls": PAGE}):
        with pytest.raises(ValueError):
            VideoMetadataProvider(checker, **bad)
    with pytest.raises(ValueError):
        VideoMetadataProvider(None, urls=(PAGE,))


def test_parse_vtt_and_intervals():
    assert parse_vtt(VTT)[0] == (50.0, 52.0, "um gato & outro")
    assert parse_vtt("00:00:02.000 --> 00:00:01.000\nx\n\n9999999999:00:00.000 --> x\n") == []
    assert len(parse_vtt("00:01.000 --> 00:02.000\n" + "<" * 1_000_000)[0][2]) <= 2_000
    cues = [(0.0, 90_000.0, "gato"), (500.0, 501.0, "gato"), (900.0, 901.0, "gato")]
    assert caption_intervals(cues, {"gato"}, 600.0, 5) == [(0.0, 30.0), (495.0, 506.0)]


def test_spaced_windows():
    assert spaced_windows(None, 5) == []
    assert spaced_windows(10.0, 5) == [(0.0, 10.0)]
    assert spaced_windows(180.0, 5) == [(0.0, 20.0), (80.0, 100.0), (160.0, 180.0)]
    assert len(spaced_windows(1e7, 5)) == 5
