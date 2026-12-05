import json
from datetime import datetime, timezone

import pytest
from conftest import FakeFetcher, ok

from motor_dataset.calculator.budget import Limits
from motor_dataset.manifest import ManifestError, approved_rows, read_manifest, write_manifest
from motor_dataset.models import Candidate
from motor_dataset.research.compliance import ComplianceResult
from motor_dataset.research.http import Response
from motor_dataset.research.orchestrator import ResearchConfig, run_research
from motor_dataset.research.scoring import canonical_url, confusing_matches, normalize_license, score
from motor_dataset.research.sources import JsonlProvider, SearxngProvider, SourceError, parse_duration


class ListProvider:
    def __init__(self, *candidates):
        self.candidates = candidates

    def search(self, query, modality, limit):
        return [c for c in self.candidates if c.modality == modality]


def image(name, **values):
    return Candidate(url=f"https://exemplo.org/{name}.jpg", modality="image",
                     source_provider="teste", query="gato", **values)


def config(**values):
    return ResearchConfig(queries=("gato",), modalities=("image",), **values)


def by_url(rows):
    return {row["url"].rsplit("/", 1)[-1]: row for row in rows}


def test_end_to_end_manifest(tmp_path, fetcher, checker):
    candidates = [image("a", title="gato", license="CC BY 4.0"), image("b"), image("c"), image("d"), image("e")]
    for name, length in (("a", 100), ("b", 200), ("c", 300), ("d", None)):
        fetcher.routes[f"https://exemplo.org/{name}.jpg"] = ok(length=length)
    rows, run = run_research(config(), [ListProvider(*candidates)], checker)
    path = tmp_path / "m.parquet"
    write_manifest(path, rows, run)
    loaded, metadata = read_manifest(path)
    found = by_url(loaded)
    assert found["d.jpg"]["size_source"] == "imputed"
    assert found["d.jpg"]["size_bytes"] == 200
    assert found["e.jpg"]["rejection_reasons"] == ["head_status_404"]
    assert found["a.jpg"]["license"] == "cc-by"
    assert metadata["counts"] == {"candidates": 5, "approved": 4, "rejected": 1}
    assert metadata["budget"]["transfer_bytes_upper"] > metadata["budget"]["transfer_bytes"]
    assert len(approved_rows(path)) == 4
    assert {method for method, url in fetcher.calls if url.endswith(".jpg")} == {"HEAD"}


def test_target_keeps_best_candidate_only(fetcher, checker):
    fetcher.routes["https://exemplo.org/a.jpg"] = ok()
    fetcher.routes["https://exemplo.org/gato.jpg"] = ok()
    rows, run = run_research(
        config(target_useful_items=0.5), [ListProvider(image("a"), image("gato", title="gato"))], checker
    )
    assert by_url(rows)["gato.jpg"]["status"] == "approved"
    assert by_url(rows)["a.jpg"]["rejection_reasons"] == ["meta_ja_atingida"]
    assert run["target_met"] is True


def test_unknown_size_without_sample_is_rejected(fetcher, checker):
    fetcher.routes["https://exemplo.org/a.jpg"] = ok(length=None)
    rows, _ = run_research(config(), [ListProvider(image("a"))], checker)
    assert rows[0]["rejection_reasons"] == ["tamanho_desconhecido"]


def test_html_is_not_an_image(fetcher, checker):
    fetcher.routes["https://exemplo.org/a.jpg"] = ok(content_type="text/html")
    rows, _ = run_research(config(), [ListProvider(image("a"))], checker)
    assert rows[0]["rejection_reasons"] == ["tipo_de_conteudo_incompativel"]


def test_video_page_size_comes_from_bitrate(fetcher, checker):
    url = "https://exemplo.org/watch"
    fetcher.routes[url] = ok(content_type="text/html", length=5)
    video = Candidate(url=url, modality="video", source_provider="t", query="gato", duration_s=10)
    rows, _ = run_research(
        ResearchConfig(queries=("gato",), modalities=("video",), video_kbps=800),
        [ListProvider(video)], checker,
    )
    assert (rows[0]["size_bytes"], rows[0]["size_source"]) == (1_000_000, "bitrate")


def test_prefilter_avoids_network(fetcher, checker):
    rows, _ = run_research(config(allowed_licenses=("cc0",)), [ListProvider(image("a"))], checker)
    assert rows[0]["rejection_reasons"] == ["licenca_nao_permitida"]
    assert rows[0]["robots_allowed"] is None
    assert fetcher.calls == []


def test_budget_limit_and_redirect_duplicates(fetcher, checker):
    fetcher.routes["https://exemplo.org/a.jpg"] = ok()
    fetcher.routes["https://exemplo.org/b.jpg"] = Response(301, {"location": "/a.jpg"})
    rows, _ = run_research(config(), [ListProvider(image("a"), image("b"))], checker)
    assert by_url(rows)["b.jpg"]["rejection_reasons"] == ["destino_duplicado"]
    rows, run = run_research(config(limits=Limits(max_transfer_bytes=10)), [ListProvider(image("a"))], checker)
    assert rows[0]["rejection_reasons"] == ["orcamento:max_transfer_bytes"]
    assert run["counts"]["approved"] == 0


def test_empty_discovery_writes_valid_manifest(tmp_path, checker):
    rows, run = run_research(config(), [ListProvider()], checker)
    write_manifest(tmp_path / "m.parquet", rows, run)
    assert read_manifest(tmp_path / "m.parquet")[0] == []


def test_manifest_refuses_unverified_approval(tmp_path, fetcher, checker):
    fetcher.routes["https://exemplo.org/a.jpg"] = ok()
    rows, run = run_research(config(), [ListProvider(image("a"))], checker)
    rows[0]["tdm_reserved"] = None
    with pytest.raises(ManifestError):
        write_manifest(tmp_path / "m.parquet", rows, run)
    assert list(tmp_path.iterdir()) == []


def test_searxng_parsing():
    base = "http://localhost:8080/search?q=gato&format=json&categories=images&pageno="
    body = json.dumps({"results": [{"img_src": "https://exemplo.org/a.jpg", "resolution": "640 x 480"}, {}]})
    fetcher = FakeFetcher({f"{base}1": Response(200, body=body.encode()),
                           f"{base}2": Response(200, body=b'{"results": []}')})
    found = SearxngProvider("http://localhost:8080", fetcher).search("gato", "image", 10)
    assert [(c.url, c.width, c.height) for c in found] == [("https://exemplo.org/a.jpg", 640, 480)]
    with pytest.raises(SourceError):
        SearxngProvider("http://localhost:8080", FakeFetcher()).search("gato", "image", 1)


def test_jsonl_provider(tmp_path):
    path = tmp_path / "c.jsonl"
    path.write_text('{"url": "https://exemplo.org/a", "modality": "text"}\n', encoding="utf-8")
    assert JsonlProvider(path).search("q", "text", 5)[0].query == "q"
    path.write_text('{"url": "x", "modality": "audio"}\n', encoding="utf-8")
    with pytest.raises(SourceError):
        JsonlProvider(path).search("q", "text", 5)


def test_normalizers():
    assert canonical_url("HTTPS://Exemplo.org:443/a?utm_source=x&b=1#f") == "https://exemplo.org/a?b=1"
    assert normalize_license("CC BY-SA 4.0") == "cc-by-sa"
    assert normalize_license("CC BY-NC 4.0") == "cc-by-nc"
    assert parse_duration("1:02:03") == 3723
    assert parse_duration("abc") is None


def hosted(fetcher, *urls):
    for url in urls:
        fetcher.routes[url] = ok()
    return [Candidate(url=url, modality="image", source_provider="t", query="gato") for url in urls]


def test_max_per_domain_uses_final_host(fetcher, checker):
    found = hosted(fetcher, "https://a.org/1.jpg", "https://A.org./2.jpg", "https://b.org/3.jpg")
    fetcher.routes["https://b.org/3.jpg"] = Response(301, {"location": "https://a.org/4.jpg"})
    fetcher.routes["https://a.org/4.jpg"] = ok()
    rows, run = run_research(config(max_per_domain=1), [ListProvider(*found)], checker)
    assert run["counts"]["approved"] == 1
    assert [r["rejection_reasons"] for r in rows if r["status"] == "rejected"] == [["limite_por_dominio"]] * 2
    assert run["max_per_domain"] == 1


def test_audit_stratum_is_reproducible(tmp_path, fetcher, checker):
    found = hosted(fetcher, *(f"https://exemplo.org/{n}.jpg" for n in range(12)))
    settings = config(target_useful_items=3, random_audit_fraction=0.5, audit_seed="s")
    rows, run = run_research(settings, [ListProvider(*found)], checker)
    again, _ = run_research(settings, [ListProvider(*found)], checker)
    strata = [row["selection_stratum"] for row in rows]
    assert strata == [row["selection_stratum"] for row in again]
    assert run["selection_strata"] == {"top": strata.count("top"), "audit": strata.count("audit")}
    assert strata.count("audit") >= 1 and run["target_met"] is True
    assert all((row["selection_stratum"] is None) == (row["status"] == "rejected") for row in rows)
    write_manifest(tmp_path / "m.parquet", rows, run)


def test_confusing_cases_match_whole_words():
    candidate = image("x", title="Gáto de BOTAS", snippet="categoria")
    assert confusing_matches(candidate, ("gato de botas", "cate", "EXEMPLO", "botas categoria")) == [
        "gato de botas", "EXEMPLO",
    ]
    assert score(candidate, ("botas",))["score_preliminary"] == pytest.approx(
        score(candidate)["score_preliminary"] - 0.25
    )


def test_confusing_case_is_penalized_not_rejected(fetcher, checker):
    found = [image("a", title="gato de botas"), image("b", title="gato")]
    for candidate in found:
        fetcher.routes[candidate.url] = ok()
    rows, run = run_research(config(confusing_cases=("botas",)), [ListProvider(*found)], checker)
    assert by_url(rows)["a.jpg"]["status"] == "approved"
    assert by_url(rows)["a.jpg"]["confusing_matches"] == ["botas"]
    assert run["confusing_cases"] == ["botas"]
    rows, _ = run_research(config(confusing_cases=("botas",), min_score=0.6), [ListProvider(*found)], checker)
    assert by_url(rows)["a.jpg"]["rejection_reasons"] == ["score_baixo"]


def test_checks_alternate_domains_and_keep_row_order(fetcher, checker):
    urls = ["https://a.org/1.jpg", "https://a.org/2.jpg", "https://b.org/3.jpg"]
    rows, _ = run_research(config(), [ListProvider(*hosted(fetcher, *urls))], checker)
    assert [url for method, url in fetcher.calls if method == "HEAD"] == [urls[0], urls[2], urls[1]]
    assert [row["url"] for row in rows] == urls


def test_run_id_checked_at_and_media_columns(tmp_path):
    moment = datetime(2020, 1, 1, tzinfo=timezone.utc)

    class Resumed:
        def check(self, url, modality):
            return ComplianceResult(True, False, [], url, ok(), checked_at=moment)

    candidate = image("a", segments=[[0, 2, "legenda"]], caption_languages=["pt"])
    rows, run = run_research(config(), [ListProvider(candidate)], Resumed(), run_id="abc")
    write_manifest(tmp_path / "m.parquet", rows, run)
    row = read_manifest(tmp_path / "m.parquet")[0][0]
    assert run["run_id"] == "abc"
    assert row["compliance_checked_at"] == moment
    assert row["segments"] == [{"start_s": 0.0, "end_s": 2.0, "source": "legenda"}]
    assert row["caption_languages"] == ["pt"]


@pytest.mark.parametrize(
    "values",
    [{"max_per_domain": 0}, {"random_audit_fraction": 1.5}, {"random_audit_fraction": float("nan")},
     {"audit_seed": 1}, {"confusing_cases": "gato"}, {"confusing_cases": ("--",)}],
)
def test_invalid_selection_config(values):
    with pytest.raises(ValueError):
        config(**values)
