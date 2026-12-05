import json
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import pytest

from motor_dataset.cli import main


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@pytest.fixture
def server(tmp_path):
    site = tmp_path / "site"
    site.mkdir()
    (site / "robots.txt").write_text("User-agent: *\nDisallow: /bloqueado")
    (site / "gato.txt").write_text("gato " * 100)
    (site / "bloqueado.txt").write_text("x")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(site)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def test_research_and_inspect_over_real_http(server, tmp_path, capsys):
    index = tmp_path / "c.jsonl"
    index.write_text(
        "".join(json.dumps({"url": f"{server}/{name}.txt", "modality": "text"}) + "\n"
                for name in ("gato", "bloqueado")),
        encoding="utf-8",
    )
    out = str(tmp_path / "m.parquet")
    arguments = ["research", "--query", "gato", "--modality", "text", "--candidates", str(index),
                 "--out", out, "--allow-private-network"]
    assert main(arguments) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["counts"] == {"candidates": 2, "approved": 1, "rejected": 1}
    assert report["rejection_reasons"] == {"robots_proibido": 1}
    assert main(["inspect", out]) == 0


def test_calc_budget_and_errors(capsys):
    assert main(["calc", "1 * h", "--to", "s"]) == 0
    assert json.loads(capsys.readouterr().out) == {"value": 3600.0, "unit": "s"}
    assert main(["budget", "--target-useful-items", "100", "--sample-bytes", "100", "200"]) == 0
    assert json.loads(capsys.readouterr().out)["budget"]["useful_items"] >= 100
    assert main(["budget", "--sample-bytes", "1"]) == 1
    assert main(["calc", "1/0"]) == 1
