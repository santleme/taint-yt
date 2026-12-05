import pytest
from conftest import FetchError, ok, text

from motor_dataset.research.compliance import ComplianceChecker
from motor_dataset.research.http import Response, UrllibFetcher
from motor_dataset.research.robots import Robots, path_matches

SITE = "https://exemplo.org"
PAGE = f"{SITE}/a.jpg"


@pytest.mark.parametrize(
    "pattern,path,expected",
    [
        ("/priv", "/private/x", True),
        ("/*.jpg$", "/a/b.jpg", True),
        ("/*.jpg$", "/a/b.jpg?x=1", False),
        ("/a*/c", "/abb/c/d", True),
        ("/a$", "/ab", False),
        ("/ab*ab$", "/ab", False),
    ],
)
def test_path_matching(pattern, path, expected):
    assert path_matches(pattern, path) is expected


def test_robots_groups_and_precedence():
    robots = Robots(
        "User-agent: *\nDisallow: /\n\n"
        "User-agent: motor-dataset\nDisallow: /priv\nAllow: /priv/ok\nCrawl-delay: 2\n"
    )
    assert robots.allowed("motor-dataset/0.1", "/livre")
    assert not robots.allowed("motor-dataset/0.1", "/priv/x")
    assert robots.allowed("motor-dataset/0.1", "/priv/ok")
    assert not robots.allowed("outro", "/livre")
    assert robots.crawl_delay("motor-dataset/0.1") == 2


def test_percent_encoding_cannot_bypass():
    assert not Robots("User-agent: *\nDisallow: /priv").allowed("x", "/%70riv")


def test_allowed_url(fetcher, checker):
    fetcher.routes[PAGE] = ok()
    result = checker.check(PAGE, "image")
    assert (result.robots_allowed, result.tdm_reserved, result.reasons) == (True, False, [])
    assert result.final_url == PAGE


def test_disallowed_url_is_never_requested(fetcher, checker):
    fetcher.routes[f"{SITE}/robots.txt"] = text("User-agent: *\nDisallow: /")
    assert checker.check(PAGE, "image").reasons == ["robots_proibido"]
    assert ("HEAD", PAGE) not in fetcher.calls


@pytest.mark.parametrize("route", [Response(503), Response(403), FetchError("x")])
def test_unverifiable_robots_fails_closed(fetcher, checker, route):
    fetcher.routes[f"{SITE}/robots.txt"] = route
    assert checker.check(PAGE, "image").reasons == ["robots_indisponivel"]


def test_ai_agent_block_counts_as_opt_out(fetcher):
    fetcher.routes[f"{SITE}/robots.txt"] = text("User-agent: GPTBot\nDisallow: /")
    fetcher.routes[PAGE] = ok()
    assert ComplianceChecker(fetcher, min_delay_s=0).check(PAGE, "image").tdm_reserved is True
    lenient = ComplianceChecker(fetcher, min_delay_s=0, tdm_agents=())
    assert lenient.check(PAGE, "image").reasons == []


def test_tdmrep_file(fetcher, checker):
    fetcher.routes[f"{SITE}/.well-known/tdmrep.json"] = text('[{"location": "/*", "tdm-reservation": 1}]')
    assert checker.check(PAGE, "image").reasons == ["tdm_reservado:tdmrep"]


def test_broken_tdmrep_fails_closed(fetcher, checker):
    fetcher.routes[f"{SITE}/.well-known/tdmrep.json"] = text("{quebrado")
    assert checker.check(PAGE, "image").reasons == ["tdmrep_indisponivel"]


@pytest.mark.parametrize(
    "headers,modality,reserved",
    [
        ({"tdm_reservation": "1"}, "text", True),
        ({"x_robots_tag": "noindex, noai"}, "text", True),
        ({"x_robots_tag": "noimageai"}, "image", True),
        ({"x_robots_tag": "noimageai"}, "text", False),
    ],
)
def test_header_opt_out(fetcher, checker, headers, modality, reserved):
    fetcher.routes[PAGE] = ok(**headers)
    assert checker.check(PAGE, modality).tdm_reserved is reserved


def test_redirect_target_is_checked(fetcher, checker):
    fetcher.routes[PAGE] = Response(302, {"location": "https://outro.org/b.jpg"})
    fetcher.routes["https://outro.org/robots.txt"] = text("User-agent: *\nDisallow: /")
    assert checker.check(PAGE, "image").reasons == ["robots_proibido"]


def test_crawl_delay_is_respected(fetcher):
    fetcher.routes[f"{SITE}/robots.txt"] = text("User-agent: *\nCrawl-delay: 5")
    fetcher.routes[PAGE] = ok()
    waits = []
    ComplianceChecker(fetcher, min_delay_s=0, sleep=waits.append, clock=lambda: 0.0).check(PAGE, "image")
    assert waits == [5]


@pytest.mark.parametrize(
    "url", ["http://127.0.0.1/x", "http://169.254.169.254/latest", "http://[::1]/", "file:///etc/passwd"]
)
def test_fetcher_blocks_internal_targets(url):
    with pytest.raises(FetchError):
        UrllibFetcher().request("HEAD", url)
