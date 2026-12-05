"""robots.txt e reserva de TDM, verificados antes de qualquer coleta.

Um host que responde ``429`` (ou ``503`` com ``Retry-After``) é respeitado:
espera curta e uma nova tentativa, ou nenhuma outra requisição nesta execução.

Só são feitas requisições a ``robots.txt``, ``/.well-known/tdmrep.json`` e
``HEAD`` nos candidatos. Na dúvida (erro de rede, 5xx, 429, arquivo ilegível), a
URL é recusada. Metatags TDM dentro de HTML exigem baixar a página e portanto
ficam a cargo do Estágio 2.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Callable
from urllib.parse import urljoin, urlsplit

from .http import MEDIA_TYPES, USER_AGENT, BlockedAddress, Fetcher, FetchError, Response
from .robots import Robots, normalize_path, path_matches

MAX_ROBOTS_BYTES = 512_000
MAX_REDIRECTS = 5
MAX_CRAWL_DELAY_S = 30.0
MAX_RETRY_AFTER_S = 30.0
AI_AGENTS = ("CCBot", "GPTBot", "Google-Extended")


class HostLimited(Exception):
    """O host pediu para reduzir o ritmo; não deve mais ser requisitado."""


def retry_after_seconds(value: str) -> float | None:
    """``Retry-After`` em segundos ou data HTTP; ``None`` se ausente ou ilegível."""
    value = value.strip()
    if re.fullmatch(r"[0-9]{1,9}", value):
        return float(value)
    try:
        moment = parsedate_to_datetime(value)
        if moment.tzinfo is None:  # "-0000" significa UTC
            moment = moment.replace(tzinfo=timezone.utc)
        return max(0.0, (moment - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return None


def host_key(url: str) -> str:
    """Mesma chave para ``host``, ``host.``, ``HOST`` e a porta padrão explícita."""
    parts = urlsplit(url)
    port = parts.port or {"http": 80, "https": 443}.get(parts.scheme.lower())
    return f"{(parts.hostname or '').rstrip('.')}:{port}"


@dataclass
class ComplianceResult:
    robots_allowed: bool | None = None
    tdm_reserved: bool | None = None
    reasons: list[str] = field(default_factory=list)
    final_url: str | None = None
    head: Response | None = None
    # Preenchido quando o resultado vem de uma verificação anterior (retomada).
    checked_at: datetime | None = None


@dataclass
class _Policy:
    """Políticas de uma origem; ``None`` significa que não foi possível verificar."""

    robots: Robots | None
    tdm_rules: list[dict] | None


class ComplianceChecker:
    def __init__(
        self,
        fetcher: Fetcher,
        user_agent: str = USER_AGENT,
        tdm_agents: tuple[str, ...] = AI_AGENTS,
        min_delay_s: float = 0.5,
        global_delay_s: float = 0.0,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.fetcher = fetcher
        self.user_agent = user_agent
        self.tdm_agents = tdm_agents
        self.min_delay_s = min_delay_s
        self.global_delay_s = global_delay_s
        self._last_any: float | None = None
        self._blocked_origins: set[str] = set()
        self._sleep = sleep
        self._clock = clock
        self._policies: dict[str, _Policy] = {}
        self._last_request: dict[str, float] = {}
        self._limited: set[str] = set()

    def _request(self, method: str, url: str, delay: float, max_bytes: int = 0) -> Response:
        """Requisita respeitando o intervalo e os pedidos de redução de ritmo."""
        host = host_key(url)
        if host in self._limited:
            raise HostLimited(host)
        for retried in (False, True):
            response = self._paced(host, method, url, delay, max_bytes)
            header = response.headers.get("retry-after", "")
            if not (response.status == 429 or (response.status == 503 and header)):
                return response
            wait = retry_after_seconds(header)
            if retried or wait is None or wait > MAX_RETRY_AFTER_S:
                break
            self._sleep(wait)
        self._limited.add(host)
        raise HostLimited(host)

    def _paced(self, host: str, method: str, url: str, delay: float, max_bytes: int) -> Response:
        ready = []
        if host in self._last_request:
            ready.append(self._last_request[host] + delay)
        if self._last_any is not None:
            ready.append(self._last_any + self.global_delay_s)
        wait = max(ready, default=0.0) - self._clock() if ready else 0.0
        if wait > 0:
            self._sleep(wait)
        try:
            return self.fetcher.request(method, url, max_bytes)
        finally:
            self._last_request[host] = self._last_any = self._clock()

    def _get_following(self, url: str) -> Response | None:
        """GET de arquivo de política, seguindo redirecionamentos."""
        try:
            for _ in range(MAX_REDIRECTS + 1):
                response = self._request("GET", url, self.min_delay_s, MAX_ROBOTS_BYTES + 1)
                location = response.headers.get("location")
                if not (300 <= response.status < 400 and location):
                    kind = response.headers.get("content-type", "").strip().lower()
                    return None if kind.startswith(MEDIA_TYPES) else response
                url = urljoin(url, location)
        except BlockedAddress:
            raise
        except (FetchError, ValueError):
            return None
        return None

    def _policy(self, origin: str) -> _Policy:
        if origin in self._blocked_origins:
            raise BlockedAddress(origin)
        if origin not in self._policies:
            try:
                self._policies[origin] = _Policy(self._load_robots(origin), self._load_tdmrep(origin))
            except BlockedAddress:
                self._blocked_origins.add(origin)
                raise
        return self._policies[origin]

    def _load_robots(self, origin: str) -> Robots | None:
        response = self._get_following(f"{origin}/robots.txt")
        if response is None:
            return None
        if 200 <= response.status < 300:
            return Robots(response.body[:MAX_ROBOTS_BYTES].decode("utf-8", "replace"))
        if 400 <= response.status < 500 and response.status not in (401, 403, 429):
            return Robots()
        return None

    def _load_tdmrep(self, origin: str) -> list[dict] | None:
        response = self._get_following(f"{origin}/.well-known/tdmrep.json")
        if response is None:
            return None
        if 400 <= response.status < 500 and response.status not in (401, 403, 429):
            return []
        if not 200 <= response.status < 300 or len(response.body) > MAX_ROBOTS_BYTES:
            return None
        try:
            rules = json.loads(response.body.decode("utf-8-sig"))
        except (ValueError, RecursionError):
            # Muitos servidores devolvem uma página HTML com status 200.
            return [] if "html" in response.headers.get("content-type", "") else None
        if isinstance(rules, list) and all(isinstance(rule, dict) for rule in rules):
            return rules
        return None

    def check(self, url: str, modality: str) -> ComplianceResult:
        """Verifica cada salto de redirecionamento antes de requisitá-lo."""
        result = ComplianceResult()
        try:
            for _ in range(MAX_REDIRECTS + 1):
                parts = urlsplit(url)
                if parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc:
                    result.reasons.append("url_invalida")
                    return result
                path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
                policy = self._policy(f"{parts.scheme}://{parts.netloc}")
                if policy.robots is None:
                    result.reasons.append("robots_indisponivel")
                    return result
                result.robots_allowed = policy.robots.allowed(self.user_agent, path)
                if not result.robots_allowed:
                    result.reasons.append("robots_proibido")
                    return result
                if any(policy.robots.explicitly_disallows(agent, path) for agent in self.tdm_agents):
                    result.tdm_reserved = True
                    result.reasons.append("tdm_reservado:robots_agente_ia")
                    return result
                if policy.tdm_rules is None:
                    result.reasons.append("tdmrep_indisponivel")
                    return result
                if self._reserved_by_file(policy.tdm_rules, path):
                    result.tdm_reserved = True
                    result.reasons.append("tdm_reservado:tdmrep")
                    return result
                crawl_delay = policy.robots.crawl_delay(self.user_agent) or 0
                if crawl_delay > MAX_CRAWL_DELAY_S:
                    result.reasons.append("crawl_delay_excessivo")
                    return result
                delay = max(self.min_delay_s, crawl_delay)
                response = self._request("HEAD", url, delay)
                source = self._reserved_by_headers(response.headers, modality)
                if source:
                    result.tdm_reserved = True
                    result.reasons.append(f"tdm_reservado:{source}")
                    return result
                location = response.headers.get("location")
                if 300 <= response.status < 400 and location:
                    url = urljoin(url, location)
                    continue
                if not 200 <= response.status < 300:
                    challenged = response.headers.get("cf-mitigated", "").strip().lower() == "challenge"
                    # Desafios anti-bot não são contornados (por exemplo, trocando por GET).
                    result.reasons.append("desafio_anti_bot" if challenged else f"head_status_{response.status}")
                    return result
                result.tdm_reserved = False
                result.final_url = url
                result.head = response
                return result
            result.reasons.append("redirecionamentos_demais")
        except HostLimited:
            result.reasons.append("host_limitado")
        except BlockedAddress:
            result.reasons.append("endereco_bloqueado")
        except FetchError:
            result.reasons.append("falha_de_rede")
        except ValueError:
            result.reasons.append("url_invalida")
        return result

    def fetch_approved(self, url: str, modality: str, max_bytes: int) -> tuple[str, Response | None]:
        """Verifica ``url`` e só então a lê, com o mesmo controle de ritmo.

        Retorna ``("", resposta)`` ou ``(motivo, None)``.
        """
        result = self.check(url, modality)
        if result.reasons or not result.final_url:
            return ",".join(result.reasons) or "nao_aprovada", None
        try:
            parts = urlsplit(result.final_url)
            policy = self._policy(f"{parts.scheme}://{parts.netloc}")
            crawl_delay = (policy.robots.crawl_delay(self.user_agent) if policy.robots else 0) or 0
            response = self._request("GET", result.final_url, max(self.min_delay_s, crawl_delay), max_bytes)
        except HostLimited:
            return "host_limitado", None
        except (FetchError, ValueError):
            return "falha_de_rede", None
        if response.status != 200:
            return f"get_status_{response.status}", None
        if self._reserved_by_headers(response.headers, modality):
            return "tdm_reservado", None
        return "", response

    @staticmethod
    def _reserved_by_file(rules: list[dict], path: str) -> bool:
        target = normalize_path(path)
        for rule in rules:
            location = rule.get("location")
            if not isinstance(location, str):
                continue
            pattern = normalize_path(location if location.startswith(("/", "*")) else f"/{location}")
            if path_matches(pattern, target):
                # Só 0 libera; qualquer outro valor é tratado como reserva.
                return str(rule.get("tdm-reservation")) != "0"
        return False

    @staticmethod
    def _reserved_by_headers(headers: dict[str, str], modality: str) -> str | None:
        if "1" in [value.strip() for value in headers.get("tdm-reservation", "").split(",")]:
            return "cabecalho_tdm"
        tokens = {token.split(":")[-1].strip().lower() for token in headers.get("x-robots-tag", "").split(",")}
        if "noai" in tokens or (modality == "image" and "noimageai" in tokens):
            return "x_robots_tag"
        return None
