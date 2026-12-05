import json

import pyarrow.parquet as pq
import pytest
from conftest import ok

from motor_dataset.calculator.budget import Assumptions, SizeSample, candidates_needed
from motor_dataset.cli import main
from motor_dataset.manifest import METADATA_KEY, SCHEMA, ManifestError, read_manifest
from motor_dataset.models import Candidate
from motor_dataset.research.http import Response
from motor_dataset.research.orchestrator import ResearchConfig, run_research
from motor_dataset.research.sources import JsonlProvider, SearxngProvider, SourceError


@pytest.mark.parametrize("encoding,title", [("utf-8-sig", "a"), ("utf-8", "a\u2028b")])
def test_jsonl_bom_and_line_separator(tmp_path, encoding, title):
    path = tmp_path / "c.jsonl"
    row = {"url": "https://exemplo.org/a", "modality": "text", "title": title}
    path.write_bytes((json.dumps(row, ensure_ascii=False) + "\r\n").encode(encoding))
    assert [c.title for c in JsonlProvider(path).search("q", "text", 5)] == [title]


class Pages:
    def __init__(self, *items):
        self.items = items

    def request(self, method, url, max_bytes=0):
        if url.endswith("pageno=1"):
            return Response(200, body=json.dumps({"results": list(self.items)}).encode())
        return Response(500)


def test_searxng_null_length_uses_duration():
    item = {"url": "https://exemplo.org/v", "length": None, "duration": "1:00"}
    assert SearxngProvider("http://s", Pages(item)).search("q", "video", 5)[0].duration_s == 60


def test_searxng_protocol_relative_image_uses_https():
    found = SearxngProvider("http://s", Pages({"img_src": "//cdn.org/a.jpg"})).search("q", "image", 5)
    assert found[0].url == "https://cdn.org/a.jpg"


def test_searxng_later_page_failure_keeps_results():
    assert len(SearxngProvider("http://s", Pages({"url": "https://exemplo.org/t"})).search("q", "text", 5)) == 1

def test_searxng_first_page_failure_is_reported():
    class Down:
        def request(self, method, url, max_bytes=0):
            return Response(500)

    with pytest.raises(SourceError):
        SearxngProvider("http://s", Down()).search("q", "text", 5)


@pytest.mark.parametrize("duration,kbps", [(9e15, 1e6), (1e-6, 1)])
def test_implausible_bitrate_size_is_unknown(fetcher, checker, duration, kbps):
    url = "https://exemplo.org/w"
    fetcher.routes[url] = ok(content_type="text/html", length=None)

    class One:
        def search(self, query, modality, limit):
            return [Candidate(url=url, modality="video", source_provider="t", query=query, duration_s=duration)]

    rows, _ = run_research(ResearchConfig(queries=("q",), modalities=("video",), video_kbps=kbps), [One()], checker)
    assert rows[0]["rejection_reasons"] == ["tamanho_desconhecido"]


@pytest.mark.parametrize(
    "values",
    [{"max_retries": 10**9}, {"egress_usd_per_gb": 1e308}, {"bandwidth_mbps": 1e-320}],
)
def test_extreme_assumptions_are_refused(values):
    with pytest.raises(ValueError):
        Assumptions(**values)


def test_huge_sample_is_refused():
    with pytest.raises(ValueError):
        SizeSample.from_sizes([10**400])
    assert main(["budget", "--items", "1", "--sample-bytes", str(10**400)]) == 1


def test_corrupt_manifest(tmp_path):
    path = tmp_path / "m.parquet"
    path.write_bytes(b"x")
    with pytest.raises(ManifestError):
        read_manifest(path)


def test_tiny_rates_do_not_overflow():
    assert candidates_needed(1e12, Assumptions(acceptance_rate=1e-300)) is None
    assert main(["budget", "--target-useful-items", "1e12", "--acceptance-rate", "1e-300",
                 "--sample-bytes", "1"]) == 1


@pytest.mark.parametrize("url", ["//", "///x", "ftp://exemplo.org/a"])
def test_searxng_drops_unusable_urls(url):
    assert SearxngProvider("http://s", Pages({"img_src": url})).search("q", "image", 5) == []


def test_searxng_strips_whitespace_before_scheme_fix():
    found = SearxngProvider("http://s", Pages({"img_src": "  //cdn.org/a.jpg "})).search("q", "image", 5)
    assert found[0].url == "https://cdn.org/a.jpg"


@pytest.mark.parametrize("raw", [b"{", b"[" * 200000])
def test_unreadable_run_metadata(tmp_path, raw):
    pq.write_table(SCHEMA.with_metadata({METADATA_KEY: raw}).empty_table(), tmp_path / "m.parquet")
    with pytest.raises(ManifestError):
        read_manifest(tmp_path / "m.parquet")
