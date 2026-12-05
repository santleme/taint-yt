"""Cliente HTTP mínimo: sem redirecionamento automático e com guarda SSRF."""

from __future__ import annotations

import http.client
import ipaddress
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Protocol
from urllib.parse import quote, urlsplit, urlunsplit

USER_AGENT = "motor-dataset/0.1"
MEDIA_TYPES = ("image/", "video/", "audio/")
# Prefixos NAT64: embutem um IPv4 que pode ser interno.
_NAT64 = (ipaddress.ip_network("64:ff9b::/96"), ipaddress.ip_network("64:ff9b:1::/48"))
_URL_SAFE = "!#$%&'()*+,/:;=?@[]-._~"


class FetchError(Exception):
    """Falha de rede ou URL bloqueada."""


class BlockedAddress(FetchError):
    """Destino recusado pela guarda SSRF."""


@dataclass(frozen=True)
class Response:
    status: int
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""
    elapsed_s: float = 0.0


class Fetcher(Protocol):
    def request(self, method: str, url: str, max_bytes: int = 0) -> Response: ...


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def to_ascii(url: str) -> str:
    """Codifica host (IDNA), caminho e consulta de URLs não ASCII."""
    parts = urlsplit(url)
    netloc = parts.netloc
    if not netloc.isascii():
        netloc = netloc.encode("idna").decode("ascii")
    path, query = (quote(value, safe=_URL_SAFE) for value in (parts.path, parts.query))
    return urlunsplit((parts.scheme, netloc, path, query, ""))


def is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%")[0])
    return ip.is_global and not any(ip in network for network in _NAT64)


def ensure_public(url: str) -> None:
    """Recusa endereços não públicos.

    A resolução é refeita pelo cliente HTTP, então isto não protege contra DNS
    rebinding; para ambientes hostis use também um proxy de saída.
    """
    host = urlsplit(url).hostname
    if not host:
        raise FetchError("URL sem host")
    try:
        addresses = {info[4][0] for info in socket.getaddrinfo(host, None)}
    except (OSError, UnicodeError) as error:
        raise FetchError(f"host não resolvido: {host}") from error
    if not all(is_public(address) for address in addresses):
        raise BlockedAddress(f"endereço não público bloqueado: {host}")


class UrllibFetcher:
    def __init__(self, user_agent: str = USER_AGENT, timeout: float = 15.0, allow_private: bool = False):
        self.user_agent = user_agent
        self.timeout = timeout
        self.allow_private = allow_private
        self._opener = urllib.request.build_opener(_NoRedirect)

    def request(self, method: str, url: str, max_bytes: int = 0) -> Response:
        """Lê no máximo ``max_bytes`` do corpo (0 = nada); nunca o corpo de mídia."""
        try:
            url = to_ascii(url)
            if urlsplit(url).scheme not in ("http", "https"):
                raise FetchError("apenas http e https são permitidos")
            if not self.allow_private:
                ensure_public(url)
            request = urllib.request.Request(
                url,
                method=method,
                headers={"User-Agent": self.user_agent, "Accept-Encoding": "identity"},
            )
            started = time.monotonic()
            try:
                reply = self._opener.open(request, timeout=self.timeout)
            except urllib.error.HTTPError as error:
                reply = error
            with reply:
                headers: dict[str, str] = {}
                for name, value in reply.headers.items():
                    key = name.lower()
                    headers[key] = f"{headers[key]}, {value}" if key in headers else value
                media = headers.get("content-type", "").strip().lower().startswith(MEDIA_TYPES)
                body = reply.read(max_bytes) if max_bytes and not media else b""
                return Response(reply.code, headers, body, time.monotonic() - started)
        except (OSError, ValueError, http.client.HTTPException) as error:
            raise FetchError(f"falha ao acessar: {error}") from error
