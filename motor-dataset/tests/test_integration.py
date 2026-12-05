import json
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import FakeFetcher, ok

from motor_dataset.calculator.budget import Assumptions, Limits, item_cost, select_within_budget
from motor_dataset.cli import main
from motor_dataset.manifest import SCHEMA, ManifestError, read_manifest, validate_rows
from motor_dataset.research.compliance import ComplianceChecker
from motor_dataset.research.video import VideoMetadataProvider
from motor_dataset.task import load_task


@pytest.fixture
def site(tmp_path):
    root = tmp_path / "site"
    root.mkdir()
    for name in ("a", "b", "c"):
        (root / f"{name}.txt").write_text("gato " * 100)
    hits = []

    class Handler(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send_head(self):
            hits.append((self.command, self.path))
            return super().send_head()

    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=str(root)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", hits
    server.shutdown()
    server.server_close()


def test_task_profile_and_resume_end_to_end(site, tmp_path, capsys):
    base, hits = site
    index = tmp_path / "c.jsonl"
    index.write_text("".join(json.dumps({"url": f"{base}/{n}.txt", "modality": "text"}) + "\n" for n in "abc"),
                     encoding="utf-8")
    task = tmp_path / "t.json"
    task.write_text(json.dumps({"queries": ["gato"], "modalities": ["text"], "max_per_domain": 2,
                                "assumptions": {"max_requests_per_s": 1000}}), encoding="utf-8")
    out = str(tmp_path / "m.parquet")
    args = ["research", "--task", str(task), "--candidates", str(index), "--out", out,
            "--allow-private-network", "--min-delay-s", "0"]
    assert main(args) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["counts"]["approved"] == 2
    assert first["rejection_reasons"] == {"limite_por_dominio": 1}
    assert [method for method, _ in hits].count("HEAD") == 3
    hits.clear()
    assert main([*args, "--resume", first["run_id"]]) == 0
    assert hits == []
    rows, run = read_manifest(out)
    assert run["resumed"] is True and run["run_id"] == first["run_id"]
    assert main([*args, "--resume", "inexistente"]) == 1


def test_cli_overrides_profile_and_requires_query(tmp_path, capsys):
    assert main(["research", "--out", str(tmp_path / "m"), "--candidates", "x"]) == 1
    assert "--query" in capsys.readouterr().err


def test_fetch_approved_reports_reason():
    url = "https://exemplo.org/l.vtt"
    checker = ComplianceChecker(FakeFetcher({url: ok(content_type="text/vtt")}), min_delay_s=0)
    reason, response = checker.fetch_approved(url, "text", 10)
    assert reason == "" and response is not None
    assert checker.fetch_approved("https://exemplo.org/x", "text", 10) == ("head_status_404", None)


def test_video_search_requires_explicit_opt_in(tmp_path, capsys):
    base = ["research", "--query", "q", "--out", str(tmp_path / "m"), "--video-search", "ytsearch"]
    assert main(base) == 1
    assert "--allow-unchecked-video-search" in capsys.readouterr().err
    assert main([*base, "--allow-unchecked-video-search", "--modality", "text"]) == 1
    assert "modalidade video" in capsys.readouterr().err


def test_audit_never_comes_from_above_the_cut():
    assumptions = Assumptions()
    big, small = item_cost(10**9, assumptions), item_cost(10, assumptions)
    ranked = [(cost, assumptions) for cost in (big, small, small, small, small)]
    limit = Limits(max_transfer_bytes=small.transfer_bytes_upper * 2)
    selection = select_within_budget(ranked, limit, audit_order=[0, 1, 2, 3, 4], audit_fraction=0.5)
    assert 0 not in selection.audit and all(index > 2 for index in selection.audit)


def test_skipped_text_is_encodable():
    provider = VideoMetadataProvider(ComplianceChecker(FakeFetcher()), urls=["https://exemplo.org/v"])
    provider._skip("u\ud800", "r\udfff")
    json.dumps(provider.skipped, ensure_ascii=False).encode()


def test_duplicate_yaml_key_is_refused(tmp_path):
    path = tmp_path / "t.yaml"
    path.write_text("queries: [a]\nqueries: [b]\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_task(path)


@pytest.mark.parametrize("change", [{"selection_stratum": "audit"}, {"segments": [{"start_s": 2.0, "end_s": 1.0}]}])
def test_manifest_validates_new_columns(change):
    row = {field.name: None for field in SCHEMA}
    row.update(record_id="r", url="u", modality="text", status="rejected", rejection_reasons=["x"],
               source_provider="p", size_source="unknown", score_relevance=0.0, score_license=0.0,
               score_metadata=0.0, score_preliminary=0.0, discovered_at=0)
    validate_rows([row])
    with pytest.raises(ManifestError):
        validate_rows([{**row, **change}])
