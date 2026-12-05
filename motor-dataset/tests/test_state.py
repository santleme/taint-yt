from datetime import datetime, timedelta, timezone

import pytest
from conftest import FakeFetcher, FetchError, ok

from motor_dataset.research.compliance import ComplianceChecker
from motor_dataset.research.http import Response
from motor_dataset.state import ResumableChecker

FIRST, SECOND = "https://a.example/1.jpg", "https://b.example/2.jpg"


class Interrupted(Exception):
    """Simula a queda do processo no meio da execução."""


def build(fetcher, path, run_id=None, **options):
    checker_options = {key: options.pop(key) for key in ("user_agent", "tdm_agents") if key in options}
    return ResumableChecker(ComplianceChecker(fetcher, min_delay_s=0, **checker_options), path, run_id, **options)


def test_resume_after_interruption_repeats_no_request(tmp_path):
    path = tmp_path / "estado" / "run.db"
    fetcher = FakeFetcher({FIRST: ok(), SECOND: Interrupted()})
    checker = build(fetcher, path)
    original = checker.check(FIRST, "image")
    assert original.checked_at is None
    with pytest.raises(Interrupted):
        checker.check(SECOND, "image")

    fetcher = FakeFetcher({SECOND: ok()})
    resumed = build(fetcher, path, checker.run_id)
    cached = resumed.check(FIRST, "image")
    assert fetcher.calls == []
    assert cached.checked_at is not None and cached.checked_at <= datetime.now(timezone.utc)
    assert (cached.reasons, cached.final_url, cached.robots_allowed, cached.tdm_reserved) == ([], FIRST, True, False)
    assert (cached.head.status, cached.head.headers, cached.head.elapsed_s) == (
        200,
        original.head.headers,
        0.1,
    )
    assert resumed.check(SECOND, "image").reasons == []
    assert all("a.example" not in url for _, url in fetcher.calls)
    assert resumed.tdm_agents == resumed.checker.tdm_agents


def test_permanent_rejection_is_cached(tmp_path):
    fetcher = FakeFetcher()
    checker = build(fetcher, tmp_path / "run.db")
    assert checker.check(FIRST, "image").reasons == ["head_status_404"]
    calls = len(fetcher.calls)
    assert checker.check(FIRST, "image").reasons == ["head_status_404"]
    assert len(fetcher.calls) == calls


@pytest.mark.parametrize(
    "routes",
    [
        {FIRST: Response(500)},
        {FIRST: Response(503)},
        {FIRST: Response(429)},
        {FIRST: FetchError("queda")},
        {"https://a.example/robots.txt": Response(500)},
        {"https://a.example/.well-known/tdmrep.json": Response(500)},
    ],
)
def test_transient_failures_are_not_cached(tmp_path, routes):
    path = tmp_path / "run.db"
    checker = build(FakeFetcher(routes), path)
    assert checker.check(FIRST, "image").reasons
    fetcher = FakeFetcher({FIRST: ok()})
    result = build(fetcher, path, checker.run_id).check(FIRST, "image")
    assert result.reasons == [] and fetcher.calls


@pytest.mark.parametrize("age", [timedelta(hours=25), timedelta(hours=-1)])
def test_stale_entries_are_rechecked(tmp_path, age):
    path = tmp_path / "run.db"
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    checker = build(FakeFetcher({FIRST: ok()}), path, now=lambda: start)
    checker.check(FIRST, "image")

    fetcher = FakeFetcher({FIRST: ok()})
    fresh = build(fetcher, path, checker.run_id, now=lambda: start + timedelta(hours=23))
    assert fresh.check(FIRST, "image").checked_at == start and fetcher.calls == []
    later = build(fetcher, path, checker.run_id, now=lambda: start + age)
    assert later.check(FIRST, "image").checked_at is None and fetcher.calls


def test_modality_and_run_are_separate(tmp_path):
    path = tmp_path / "run.db"
    fetcher = FakeFetcher({FIRST: ok()})
    checker = build(fetcher, path)
    checker.check(FIRST, "image")
    for other, modality in ((checker, "video"), (build(fetcher, path), "image")):
        calls = len(fetcher.calls)
        other.check(FIRST, modality)
        assert len(fetcher.calls) > calls


def test_resume_refuses_unknown_run(tmp_path):
    path = tmp_path / "run.db"
    with pytest.raises(ValueError, match="desconhecida"):
        build(FakeFetcher(), path, "inexistente")
    assert not path.exists()
    build(FakeFetcher(), path)
    with pytest.raises(ValueError, match="desconhecida"):
        build(FakeFetcher(), path, "inexistente")


@pytest.mark.parametrize(
    "change, name",
    [
        ({"user_agent": "outro/1"}, "user_agent"),
        ({"tdm_agents": ()}, "tdm_agents"),
        ({"task_fingerprint": "def"}, "task_fingerprint"),
        ({"private": True}, "allow_private_network"),
    ],
)
def test_resume_refuses_changed_settings(tmp_path, change, name):
    path = tmp_path / "run.db"
    run_id = build(FakeFetcher(), path, task_fingerprint="abc").run_id
    fetcher = FakeFetcher()
    options = {"task_fingerprint": "abc", **change}
    fetcher.allow_private = options.pop("private", False)
    with pytest.raises(ValueError, match=name):
        build(fetcher, path, run_id, **options)


def test_corrupt_database_is_a_value_error(tmp_path):
    path = tmp_path / "run.db"
    path.write_bytes(b"isto nao e sqlite" * 100)
    with pytest.raises(ValueError):
        build(FakeFetcher(), path)
