import json
import sys
from pathlib import Path

import pytest

from motor_dataset.research.orchestrator import ResearchConfig
from motor_dataset.task import MAX_TASK_BYTES, load_task, research_kwargs, task_fingerprint

EXAMPLE = Path(__file__).parent.parent / "config" / "task.example.yaml"


def write(tmp_path, data, name="task.json"):
    path = tmp_path / name
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return path


def test_example_builds_research_config():
    pytest.importorskip("yaml")
    config = ResearchConfig(**research_kwargs(load_task(EXAMPLE)))
    assert config.modalities == ("image", "video", "text")
    assert config.max_per_domain == 100
    assert config.limits.max_cost_usd == 10
    assert config.assumptions.concurrency == 8


def test_json_works_without_yaml(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "yaml", None)
    profile = load_task(write(tmp_path, {"queries": ["gato"]}))
    assert research_kwargs(profile)["queries"] == ("gato",)
    with pytest.raises(ValueError, match="extra"):
        load_task(write(tmp_path, "queries: [gato]", "task.yaml"))


def test_overrides_merge_and_ignore_none(tmp_path):
    profile = load_task(
        write(tmp_path, {"queries": ["gato"], "min_score": 0.5, "limits": {"max_requests": 10}})
    )
    kwargs = research_kwargs(
        profile,
        limits={"max_cost_usd": 2.0, "max_requests": None},
        assumptions={"latency_s": 1.0},
        queries=["cão"],
        min_score=None,
    )
    assert kwargs["queries"] == ("cão",) and kwargs["min_score"] == 0.5
    assert (kwargs["limits"].max_requests, kwargs["limits"].max_cost_usd) == (10, 2.0)
    assert kwargs["assumptions"].latency_s == 1.0
    with pytest.raises(ValueError):
        research_kwargs(profile, inexistente=1)
    with pytest.raises(ValueError):
        research_kwargs(profile, limits={"inexistente": 1})


@pytest.mark.parametrize(
    "data",
    [
        [],
        {},
        {"queries": []},
        {"queries": "gato"},
        {"queries": [""]},
        {"queries": [1]},
        {"queries": ["a"], "extra": 1},
        {"queries": ["a"], "modalities": ["audio"]},
        {"queries": ["a"], "limit_per_query": "5"},
        {"queries": ["a"], "limit_per_query": True},
        {"queries": ["a"], "limit_per_query": 1.5},
        {"queries": ["a"], "min_score": None},
        {"queries": ["a"], "max_per_domain": 0},
        {"queries": ["a"], "random_audit_fraction": 1.5},
        {"queries": ["a"], "audit_seed": 42},
        {"queries": ["a"], "limits": {"max_requests": -1}},
        {"queries": ["a"], "limits": {"outro": 1}},
        {"queries": ["a"], "assumptions": {"failure_rate": 2}},
        {"queries": ["a"], "assumptions": {"max_retries": 1.5}},
        {"queries": ["a"], "assumptions": []},
        '{"queries": ["a"], "min_score": NaN}',
        '{"queries": ["a"], "queries": ["b"]}',
        "[" * 100_000,
        " " * (MAX_TASK_BYTES + 1),
        "{",
    ],
)
def test_invalid_profiles(tmp_path, data):
    with pytest.raises(ValueError):
        load_task(write(tmp_path, data))


@pytest.mark.parametrize("text", ["queries: [a", "!!python/object/apply:os.getcwd []", "queries: !!bool x", "queries: !!timestamp x", "1: 2\nx: 3"])
def test_invalid_yaml(tmp_path, text):
    pytest.importorskip("yaml")
    with pytest.raises(ValueError):
        load_task(write(tmp_path, text, "task.yaml"))


def test_fingerprint_ignores_format_but_not_content(tmp_path):
    first = load_task(write(tmp_path, '{"queries": ["a"], "min_score": 1}', "a.json"))
    same = load_task(write(tmp_path, '{"min_score": 1.0,\n "queries": ["a"]}', "b.json"))
    other = load_task(write(tmp_path, {"queries": ["b"], "min_score": 1}, "c.json"))
    assert task_fingerprint(first) == task_fingerprint(same) != task_fingerprint(other)
