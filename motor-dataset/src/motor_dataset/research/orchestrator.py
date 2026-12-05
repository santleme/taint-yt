"""Fluxo do Estágio 1: descobrir, filtrar, verificar, estimar e aprovar."""

from __future__ import annotations

import hashlib
import math
import re
import statistics
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from urllib.parse import urlsplit

from ..calculator.budget import (
    Assumptions,
    Limits,
    Selection,
    SizeSample,
    item_cost,
    select_within_budget,
)
from ..models import MODALITIES, Candidate
from .compliance import ComplianceChecker, ComplianceResult
from .scoring import CONFUSING_PENALTY, canonical_url, confusing_matches, normalize_license, score, words
from .sources import SourceProvider


@dataclass(frozen=True)
class ResearchConfig:
    queries: tuple[str, ...]
    modalities: tuple[str, ...] = MODALITIES
    limit_per_query: int = 50
    allowed_licenses: tuple[str, ...] | None = None
    min_score: float = 0.0
    min_width: int = 0
    min_height: int = 0
    max_duration_s: float | None = None
    video_kbps: float | None = None
    min_sample: int = 3
    target_useful_items: float | None = None
    limits: Limits = field(default_factory=Limits)
    assumptions: Assumptions = field(default_factory=Assumptions)
    # Máximo de aprovados por host da URL final.
    max_per_domain: int | None = None
    # Parcela das aprovações sorteada fora do topo do ranking, reproduzível pela semente.
    random_audit_fraction: float = 0.0
    audit_seed: str = "auditoria"
    # Termos ou expressões que indicam negativos difíceis; ver ``scoring.confusing_matches``.
    confusing_cases: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.queries or not all(query.strip() for query in self.queries):
            raise ValueError("informe ao menos uma consulta não vazia")
        if not self.modalities or set(self.modalities) - set(MODALITIES):
            raise ValueError("modalidades inválidas")
        if self.limit_per_query < 1 or self.min_sample < 1:
            raise ValueError("limit_per_query e min_sample devem ser positivos")
        for name in ("min_score", "min_width", "min_height", "max_duration_s", "video_kbps", "target_useful_items"):
            value = getattr(self, name)
            if value is not None and not (math.isfinite(value) and value >= 0):
                raise ValueError(f"{name} deve ser um número finito não negativo")
        cap = self.max_per_domain
        if cap is not None and (isinstance(cap, bool) or not isinstance(cap, int) or cap < 1):
            raise ValueError("max_per_domain deve ser um inteiro positivo")
        fraction = self.random_audit_fraction
        if isinstance(fraction, bool) or not isinstance(fraction, (int, float)) or not 0 <= fraction <= 1:
            raise ValueError("random_audit_fraction deve estar entre 0 e 1")
        if not isinstance(self.audit_seed, str):
            raise ValueError("audit_seed deve ser texto")
        self.audit_seed.encode("utf-8")  # recusa surrogates isolados
        if not isinstance(self.confusing_cases, (list, tuple)) or not all(
            isinstance(case, str) and words(case).strip() for case in self.confusing_cases
        ):
            raise ValueError("confusing_cases deve ser uma sequência de termos com ao menos uma palavra")
        for case in self.confusing_cases:
            case.encode("utf-8")
        object.__setattr__(self, "confusing_cases", tuple(self.confusing_cases))


@dataclass
class _Entry:
    candidate: Candidate
    scores: dict[str, float]
    reasons: list[str]
    compliance: ComplianceResult = field(default_factory=ComplianceResult)
    checked_at: datetime | None = None
    size: int | None = None
    size_source: str = "unknown"
    upper: float | None = None
    mime: str | None = None
    confusing: list[str] = field(default_factory=list)
    stratum: str | None = None


def _domain(url: str) -> str:
    """Host sem caixa, porta ou ponto final; a própria URL se for ilegível."""
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return url
    return host.rstrip(".") if host else url


def _interleave(entries: list[_Entry]) -> list[_Entry]:
    """Alterna entre domínios, preservando a ordem de descoberta dentro de cada um."""
    queues: dict[str, list[_Entry]] = {}
    for entry in entries:
        queues.setdefault(_domain(entry.candidate.url), []).append(entry)
    rounds = max(map(len, queues.values()), default=0)
    return [queue[turn] for turn in range(rounds) for queue in queues.values() if turn < len(queue)]


def _audit_rank(seed: str, url: str) -> str:
    return hashlib.sha256(f"{seed}\0{canonical_url(url)}".encode("utf-8")).hexdigest()


def discover(config: ResearchConfig, providers: list[SourceProvider]) -> list[Candidate]:
    """Consulta todos os provedores e remove URLs repetidas."""
    found: dict[tuple[str, str], Candidate] = {}
    for query in config.queries:
        for modality in config.modalities:
            for provider in providers:
                for candidate in provider.search(query, modality, config.limit_per_query):
                    found.setdefault((canonical_url(candidate.url), modality), candidate)
    return list(found.values())


def _prefilter(candidate: Candidate, scores: dict, config: ResearchConfig) -> list[str]:
    """Filtros de metadados, aplicados antes de tocar na rede."""
    reasons = []
    if config.allowed_licenses is not None:
        allowed = {normalize_license(name) for name in config.allowed_licenses}
        if normalize_license(candidate.license) not in allowed:
            reasons.append("licenca_nao_permitida")
    if scores["score_preliminary"] < config.min_score:
        reasons.append("score_baixo")
    if candidate.modality != "text":
        for name, minimum in (("width", config.min_width), ("height", config.min_height)):
            value = getattr(candidate, name)
            if minimum and (value is None or value < minimum):
                reasons.append(f"{name}_insuficiente_ou_desconhecida")
    if candidate.modality == "video" and config.max_duration_s is not None:
        if candidate.duration_s is None or candidate.duration_s > config.max_duration_s:
            reasons.append("duracao_excedida_ou_desconhecida")
    return reasons


def _content_matches(modality: str, mime: str) -> bool:
    if modality == "text":
        return not mime.startswith(("image/", "video/", "audio/"))
    return mime.startswith(f"{modality}/")


def _resolve_size(entry: _Entry, config: ResearchConfig) -> None:
    candidate, head = entry.candidate, entry.compliance.head
    headers = head.headers if head else {}
    mime = headers.get("content-type", "").split(";")[0].strip().lower()
    entry.mime = mime or candidate.mime_type
    matches = bool(mime) and _content_matches(candidate.modality, mime)
    # Uma página HTML pode apresentar um vídeo; seu tamanho não é o do vídeo.
    video_page = candidate.modality == "video" and mime in ("text/html", "application/xhtml+xml")
    if mime and not matches and not video_page:
        entry.reasons.append("tipo_de_conteudo_incompativel")
        return
    length = headers.get("content-length", "").strip()
    if matches and re.fullmatch(r"[0-9]{1,15}", length) and int(length) > 0:
        entry.size, entry.size_source = int(length), "head"
    elif candidate.size_bytes:
        entry.size, entry.size_source = candidate.size_bytes, "declared"
    elif candidate.modality == "video" and config.video_kbps and candidate.duration_s:
        estimated = candidate.duration_s * config.video_kbps * 1000 / 8
        if 1 <= estimated < 2**53:
            entry.size, entry.size_source = round(estimated), "bitrate"


def _impute_sizes(entries: list[_Entry], config: ResearchConfig) -> dict[str, dict]:
    """Preenche tamanhos ausentes pela amostra de tamanhos observados."""
    samples: dict[str, dict] = {}
    for modality in config.modalities:
        group = [e for e in entries if e.candidate.modality == modality and not e.reasons]
        observed = [e.size for e in group if e.size_source in ("head", "declared")]
        sample = SizeSample.from_sizes(observed) if len(observed) >= config.min_sample else None
        if sample:
            samples[modality] = asdict(sample)
        for entry in group:
            if entry.size is not None:
                continue
            if sample:
                entry.size = round(sample.mean_bytes)
                entry.upper = sample.upper_bytes
                entry.size_source = "imputed"
            else:
                entry.reasons.append("tamanho_desconhecido")
    return samples


def _row(entry: _Entry, now: datetime) -> dict:
    candidate = entry.candidate
    key = f"{candidate.modality}\n{canonical_url(candidate.url)}"
    return {
        "record_id": hashlib.sha256(key.encode()).hexdigest(),
        "url": candidate.url,
        "final_url": entry.compliance.final_url,
        "modality": candidate.modality,
        "status": "rejected" if entry.reasons else "approved",
        "rejection_reasons": entry.reasons,
        "title": candidate.title,
        "source_provider": candidate.source_provider,
        "query": candidate.query,
        "mime_type": entry.mime or candidate.mime_type,
        "size_bytes": entry.size,
        "size_source": entry.size_source,
        "width": candidate.width,
        "height": candidate.height,
        "duration_s": candidate.duration_s,
        "license": normalize_license(candidate.license),
        "robots_allowed": entry.compliance.robots_allowed,
        "tdm_reserved": entry.compliance.tdm_reserved,
        "compliance_checked_at": entry.checked_at,
        **entry.scores,
        "expected_requests": None,
        "expected_transfer_bytes": None,
        "expected_storage_bytes": None,
        "discovered_at": now,
        "segments": [
            {"start_s": start, "end_s": end, "source": source} for start, end, source in candidate.segments
        ],
        "caption_languages": list(candidate.caption_languages),
        "confusing_matches": entry.confusing,
        "selection_stratum": entry.stratum,
    }


def run_research(
    config: ResearchConfig,
    providers: list[SourceProvider],
    checker: ComplianceChecker,
    run_id: str | None = None,
) -> tuple[list[dict], dict]:
    """Retorna ``(linhas do manifesto, metadados da execução)``."""
    started = datetime.now(timezone.utc)
    entries = []
    for candidate in discover(config, providers):
        scores = score(candidate, config.confusing_cases)
        entry = _Entry(candidate, scores, _prefilter(candidate, scores, config))
        entry.confusing = confusing_matches(candidate, config.confusing_cases)
        entries.append(entry)

    # A rede é visitada alternando domínios; as linhas mantêm a ordem de descoberta.
    for entry in _interleave([e for e in entries if not e.reasons]):
        entry.compliance = checker.check(entry.candidate.url, entry.candidate.modality)
        entry.checked_at = entry.compliance.checked_at
        if entry.checked_at is None:
            entry.checked_at = datetime.now(timezone.utc)
        entry.reasons = list(entry.compliance.reasons)
        if not entry.reasons:
            _resolve_size(entry, config)

    samples = _impute_sizes(entries, config)
    latencies = [e.compliance.head.elapsed_s for e in entries if e.compliance.head]
    measured = statistics.median(latencies) if latencies else 0.0
    assumptions = config.assumptions
    if measured > 0:
        assumptions = Assumptions(**{**asdict(assumptions), "latency_s": measured})

    # Maior score primeiro; no empate, o menor; a URL garante determinismo.
    eligible = sorted(
        (e for e in entries if not e.reasons),
        key=lambda e: (-e.scores["score_preliminary"], e.size, e.candidate.url),
    )
    unique, seen_final = [], set()
    for entry in eligible:
        key = (entry.candidate.modality, canonical_url(entry.compliance.final_url))
        if key in seen_final:
            entry.reasons.append("destino_duplicado")
        else:
            seen_final.add(key)
            unique.append(entry)

    costs = [(item_cost(e.size, assumptions, e.upper), assumptions) for e in unique]
    selection: Selection = select_within_budget(
        costs,
        config.limits,
        config.target_useful_items,
        groups=[_domain(e.compliance.final_url) for e in unique],
        max_per_group=config.max_per_domain,
        audit_order=sorted(range(len(unique)), key=lambda i: _audit_rank(config.audit_seed, unique[i].candidate.url)),
        audit_fraction=config.random_audit_fraction,
    )
    for index, reasons in selection.rejected.items():
        unique[index].reasons.extend(reasons)
    audited = set(selection.audit)
    for index in selection.selected:
        unique[index].stratum = "audit" if index in audited else "top"

    rows = [_row(entry, started) for entry in entries]
    by_entry = dict(zip(map(id, entries), rows))
    for index in selection.selected:
        cost = costs[index][0]
        by_entry[id(unique[index])].update(
            expected_requests=cost.requests,
            expected_transfer_bytes=cost.transfer_bytes,
            expected_storage_bytes=cost.storage_bytes,
        )
    run = {
        "run_id": str(uuid.uuid4()) if run_id is None else run_id,
        "created_at": started.isoformat(),
        "queries": list(config.queries),
        "modalities": list(config.modalities),
        "assumptions": asdict(assumptions),
        "latency_source": "head_mediana" if measured > 0 else "premissa",
        "limits": asdict(config.limits),
        "size_samples": samples,
        "max_per_domain": config.max_per_domain,
        "random_audit_fraction": config.random_audit_fraction,
        "audit_seed": config.audit_seed,
        "confusing_cases": list(config.confusing_cases),
        "confusing_penalty": CONFUSING_PENALTY,
        "selection_strata": {
            "top": len(selection.selected) - len(selection.audit),
            "audit": len(selection.audit),
        },
        "target_useful_items": config.target_useful_items,
        "target_met": selection.target_met,
        "budget": asdict(selection.estimate),
        "counts": {
            "candidates": len(rows),
            "approved": len(selection.selected),
            "rejected": len(rows) - len(selection.selected),
        },
    }
    return rows, run
