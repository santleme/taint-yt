import pytest
from conftest import FakeFetcher, ok

from motor_dataset.research.compliance import ComplianceChecker, retry_after_seconds
from motor_dataset.research.http import BlockedAddress, Response, UrllibFetcher
from motor_dataset.research.scoring import normalize_license

SITE = "https://exemplo.org"
A, B = f"{SITE}/a.jpg", f"{SITE}/b.jpg"


class Sequence(FakeFetcher):
    """Rotas com lista devolvem uma resposta por chamada; a última se repete."""

    def request(self, method, url, max_bytes=0):
        route = self.routes.get(url)
        if isinstance(route, list):
            self.calls.append((method, url))
            return route.pop(0) if len(route) > 1 else route[0]
        return super().request(method, url, max_bytes)


def make(routes):
    fetcher, waits = Sequence(routes), []
    return fetcher, waits, ComplianceChecker(fetcher, min_delay_s=0, sleep=waits.append, clock=lambda: 0.0)


@pytest.mark.parametrize("headers", [{"retry-after": "600"}, {}, {"retry-after": "lixo"}])
def test_429_stops_requests_to_host(headers):
    fetcher, waits, checker = make({A: Response(429, headers), B: ok()})
    assert checker.check(A, "image").reasons == ["host_limitado"]
    before = len(fetcher.calls)
    assert checker.check(B, "image").reasons == ["host_limitado"]
    assert len(fetcher.calls) == before and waits == []


def test_short_retry_after_is_honored_once():
    fetcher, waits, checker = make({A: [Response(429, {"retry-after": "7"}), ok()]})
    assert checker.check(A, "image").reasons == []
    assert waits == [7]


def test_repeated_429_gives_up():
    fetcher, waits, checker = make({A: Response(503, {"retry-after": "1"})})
    assert checker.check(A, "image").reasons == ["host_limitado"]
    assert fetcher.calls.count(("HEAD", A)) == 2


def test_other_hosts_are_unaffected():
    other = "https://outro.org/c.jpg"
    _, _, checker = make({A: Response(429), other: ok()})
    checker.check(A, "image")
    assert checker.check(other, "image").reasons == []


def test_429_on_robots():
    fetcher, _, checker = make({f"{SITE}/robots.txt": Response(429)})
    assert checker.check(A, "image").reasons == ["host_limitado"]
    assert len(fetcher.calls) == 1


def test_retry_after_formats():
    assert retry_after_seconds("120") == 120
    assert retry_after_seconds("Wed, 21 Oct 2015 07:28:00 GMT") == 0
    assert retry_after_seconds("9" * 5000) is None
    assert retry_after_seconds("") is None


def test_anti_bot_challenge_is_not_bypassed():
    fetcher, _, checker = make({A: Response(403, {"cf-mitigated": "challenge"})})
    assert checker.check(A, "image").reasons == ["desafio_anti_bot"]
    assert ("GET", A) not in fetcher.calls


def test_blocked_address_reason():
    checker = ComplianceChecker(UrllibFetcher(), min_delay_s=0)
    assert checker.check("http://127.0.0.1:22/x", "text").reasons == ["endereco_bloqueado"]


def test_ported_license():
    assert normalize_license("CC BY 2.0 FR") == "cc-by"
    assert normalize_license("cc-by-sa-3.0-igo") == "cc-by-sa"
    assert normalize_license("CC BY-NC-ND 2.0") == "cc-by-nc-nd"


@pytest.mark.parametrize("name", ["CC BY 4.0 NC", "cc-by-2.0-nd", "cc-by-3.0-sa"])
def test_restrictions_are_never_dropped(name):
    assert normalize_license(name) != "cc-by"


def test_global_rate_applies_across_hosts():
    waits = []
    checker = ComplianceChecker(FakeFetcher({A: ok()}), min_delay_s=0, global_delay_s=2,
                                sleep=waits.append, clock=lambda: 0.0)
    checker.check(A, "image")
    checker.check("https://outro.org/c.jpg", "image")
    assert waits and set(waits) == {2}
    assert len(waits) == 5  # toda requisição após a primeira espera


@pytest.mark.parametrize("variant", ["https://EXEMPLO.org:443/b.jpg", "https://exemplo.org./b.jpg"])
def test_limited_host_cannot_be_respelled(variant):
    fetcher, _, checker = make({A: Response(429)})
    checker.check(A, "image")
    before = len(fetcher.calls)
    assert checker.check(variant, "image").reasons == ["host_limitado"]
    assert len(fetcher.calls) == before


def test_blocked_policy_redirect_is_cached():
    class Blocking(FakeFetcher):
        def request(self, method, url, max_bytes=0):
            if "interno" in url:
                raise BlockedAddress("x")
            return super().request(method, url, max_bytes)

    fetcher = Blocking({f"{SITE}/robots.txt": Response(302, {"location": "http://interno/r"})})
    checker = ComplianceChecker(fetcher, min_delay_s=0)
    for url in (A, B):
        assert checker.check(url, "image").reasons == ["endereco_bloqueado"]
    assert len(fetcher.calls) == 1


def test_retry_after_negative_zero_offset():
    assert retry_after_seconds("Wed, 21 Oct 2015 07:28:00 -0000") == 0
