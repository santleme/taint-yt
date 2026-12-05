import json

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from conftest import FakeFetcher, ok, text

from motor_dataset.calculator.budget import Limits
from motor_dataset.cli import main
from motor_dataset.manifest import METADATA_KEY, SCHEMA, ManifestError, read_manifest
from motor_dataset.models import Candidate
from motor_dataset.research.compliance import ComplianceChecker
from motor_dataset.research.http import Response, is_public, to_ascii
from motor_dataset.research.orchestrator import ResearchConfig, run_research
from motor_dataset.research.sources import JsonlProvider, SearxngProvider, SourceError

URL = "https://exemplo.org/a.jpg"


class One:
    def search(self, query, modality, limit):
        return [Candidate(url=URL, modality="image", source_provider="t", query=query)]


@pytest.mark.parametrize("length", ["9" * 5000, "-1", "\u00b2"])
def test_hostile_content_length(fetcher, checker, length):
    fetcher.routes[URL] = ok(length=length)
    rows, _ = run_research(ResearchConfig(queries=("g",), modalities=("image",)), [One()], checker)
    assert rows[0]["rejection_reasons"] == ["tamanho_desconhecido"]


def test_deeply_nested_search_json():
    url = "http://s/search?q=g&format=json&categories=images&pageno=1"
    provider = SearxngProvider("http://s", FakeFetcher({url: Response(200, body=b"[" * 200000)}))
    with pytest.raises(SourceError):
        provider.search("g", "image", 1)


@pytest.mark.parametrize(
    "line",
    ['[1]', '{"url": 123, "modality": "text"}', '{"url": "u", "modality": "text", "title": 1}',
     '{"url": "u", "modality": "text", "license": 5}', '{"url": "u", "modality": "text", "size_bytes": true}',
     '{"url": "u", "modality": "text", "title": "\\ud800"}'],
)
def test_bad_jsonl_types(tmp_path, line):
    path = tmp_path / "c.jsonl"
    path.write_text(line, encoding="utf-8")
    with pytest.raises(SourceError):
        JsonlProvider(path).search("g", "text", 1)


@pytest.mark.parametrize("run", [[], {"schema_version": "1.0"}])
def test_incomplete_run_metadata(tmp_path, run):
    table = SCHEMA.with_metadata({METADATA_KEY: json.dumps(run).encode()}).empty_table()
    pq.write_table(table, tmp_path / "m.parquet")
    with pytest.raises(ManifestError):
        read_manifest(tmp_path / "m.parquet")


def test_wrong_column_type(tmp_path):
    run = {"schema_version": "1.0", "counts": {}, "target_met": None, "budget": {}}
    index = SCHEMA.get_field_index("size_bytes")
    schema = SCHEMA.set(index, pa.field("size_bytes", pa.string()))
    table = schema.with_metadata({METADATA_KEY: json.dumps(run).encode()}).empty_table()
    pq.write_table(table, tmp_path / "m.parquet")
    with pytest.raises(ManifestError):
        read_manifest(tmp_path / "m.parquet")


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -1])
def test_non_finite_limits_and_targets(value):
    with pytest.raises(ValueError):
        Limits(max_cost_usd=value)
    with pytest.raises(ValueError):
        ResearchConfig(queries=("g",), target_useful_items=value)


def test_infinite_budget_target(capsys):
    assert main(["budget", "--target-useful-items", "inf", "--sample-bytes", "1"]) == 1


def test_non_ascii_url():
    assert to_ascii("https://ex\u00e9mplo.org/caf\u00e9.png?q=a%20b") == (
        "https://xn--exmplo-cva.org/caf%C3%A9.png?q=a%20b")


def test_nat64_is_not_public():
    assert not is_public("64:ff9b::7f00:1")
    assert is_public("8.8.8.8")


@pytest.mark.parametrize(
    "route,reason",
    [(Response(403), "tdmrep_indisponivel"),
     (text('[{"location": "/", "tdm-reservation": true}]'), "tdm_reservado:tdmrep")],
)
def test_strict_tdmrep(fetcher, route, reason):
    fetcher.routes["https://exemplo.org/.well-known/tdmrep.json"] = route
    assert ComplianceChecker(fetcher, min_delay_s=0).check(URL, "image").reasons == [reason]


def test_media_served_as_policy_file(fetcher, checker):
    fetcher.routes["https://exemplo.org/robots.txt"] = ok()
    assert checker.check(URL, "image").reasons == ["robots_indisponivel"]
