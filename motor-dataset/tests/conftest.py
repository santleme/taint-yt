import pytest

from motor_dataset.research.compliance import ComplianceChecker
from motor_dataset.research.http import FetchError, Response


class FakeFetcher:
    """Respostas por URL; o que não estiver mapeado devolve 404."""

    def __init__(self, routes=None):
        self.routes = routes or {}
        self.calls = []

    def request(self, method, url, max_bytes=0):
        self.calls.append((method, url))
        route = self.routes.get(url, Response(404))
        if isinstance(route, Exception):
            raise route
        return route


@pytest.fixture
def fetcher():
    return FakeFetcher()


@pytest.fixture
def checker(fetcher):
    return ComplianceChecker(fetcher, min_delay_s=0)


def ok(content_type="image/jpeg", length=1000, **headers):
    values = {"content-type": content_type}
    if length is not None:
        values["content-length"] = str(length)
    values.update({name.replace("_", "-"): value for name, value in headers.items()})
    return Response(200, values, elapsed_s=0.1)


def text(body, status=200):
    return Response(status, {"content-type": "text/plain"}, body.encode())


__all__ = ["FakeFetcher", "FetchError", "ok", "text"]
