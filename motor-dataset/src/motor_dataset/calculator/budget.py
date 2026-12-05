"""Calculadora de orçamento e eficiência ("menos dados, mais resultado").

Todas as saídas são estimativas derivadas de premissas explícitas. A eficiência
mede itens úteis esperados por recurso gasto; não prevê desempenho de modelo.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import asdict, dataclass

GB = 1_000_000_000
Z_95 = 1.96
# Faixas que mantêm toda a aritmética finita e os laços curtos.
MAX_VALUE = 1e12
MIN_POSITIVE = 1e-9
MAX_RETRIES = 100


def _check_rate(name: str, value: float) -> None:
    if not 0 <= value <= 1:
        raise ValueError(f"{name} deve estar entre 0 e 1")


@dataclass(frozen=True)
class SizeSample:
    """Estimativa de tamanho médio a partir de tamanhos observados."""

    count: int
    mean_bytes: float
    upper_bytes: float

    @classmethod
    def from_sizes(cls, sizes: list[int]) -> "SizeSample":
        """Limite superior = média + 1,96 erros padrão (aproximação normal).

        Com poucas observações ou cauda pesada o limite pode subestimar. Com uma
        única observação não há dispersão, então adota-se o dobro da média.
        """
        if not sizes or any(not 0 <= size < 2**53 for size in sizes):
            raise ValueError("a amostra precisa de tamanhos entre 0 e 2^53")
        mean = statistics.fmean(sizes)
        if len(sizes) == 1:
            return cls(1, mean, 2 * mean)
        error = statistics.stdev(sizes) / math.sqrt(len(sizes))
        return cls(len(sizes), mean, mean + Z_95 * error)


@dataclass(frozen=True)
class Assumptions:
    failure_rate: float = 0.05
    max_retries: int = 3
    failed_transfer_fraction: float = 0.5
    requests_per_item: int = 1
    bandwidth_mbps: float = 100.0
    latency_s: float = 0.2
    concurrency: int = 8
    max_requests_per_s: float = 10.0
    duplicate_rate: float = 0.1
    acceptance_rate: float = 0.8
    storage_ratio: float = 1.0
    storage_months: float = 1.0
    egress_reads: float = 1.0
    storage_usd_per_gb_month: float = 0.023
    egress_usd_per_gb: float = 0.09
    usd_per_1000_requests: float = 0.0

    def __post_init__(self) -> None:
        for name, value in asdict(self).items():
            if not 0 <= value <= MAX_VALUE:  # também recusa NaN e infinito
                raise ValueError(f"{name} deve estar entre 0 e {MAX_VALUE:g}")
        if self.max_retries > MAX_RETRIES:
            raise ValueError(f"max_retries deve ser no máximo {MAX_RETRIES}")
        for name in ("failure_rate", "failed_transfer_fraction", "duplicate_rate", "acceptance_rate"):
            _check_rate(name, getattr(self, name))
        for name in ("bandwidth_mbps", "concurrency", "max_requests_per_s", "requests_per_item"):
            if getattr(self, name) < MIN_POSITIVE:
                raise ValueError(f"{name} deve ser pelo menos {MIN_POSITIVE:g}")

    @property
    def expected_attempts(self) -> float:
        """Tentativas esperadas por requisição com falhas independentes."""
        return sum(self.failure_rate**attempt for attempt in range(int(self.max_retries) + 1))

    @property
    def success_probability(self) -> float:
        return 1 - self.failure_rate ** (int(self.max_retries) + 1)


@dataclass(frozen=True)
class ItemCost:
    """Custo esperado de um item candidato (todas as grandezas são aditivas)."""

    requests: float
    transfer_bytes: float
    transfer_bytes_upper: float
    storage_bytes: float
    storage_bytes_upper: float
    useful_items: float


def item_cost(size_bytes: float, assumptions: Assumptions, upper_bytes: float | None = None) -> ItemCost:
    """``upper_bytes`` só difere de ``size_bytes`` quando o tamanho foi imputado."""
    upper = size_bytes if upper_bytes is None else upper_bytes
    attempts, success = assumptions.expected_attempts, assumptions.success_probability
    transfer_factor = success + (attempts - success) * assumptions.failed_transfer_fraction
    stored_factor = success * assumptions.storage_ratio
    return ItemCost(
        requests=attempts * assumptions.requests_per_item,
        transfer_bytes=size_bytes * transfer_factor,
        transfer_bytes_upper=upper * transfer_factor,
        storage_bytes=size_bytes * stored_factor,
        storage_bytes_upper=upper * stored_factor,
        useful_items=success * (1 - assumptions.duplicate_rate) * assumptions.acceptance_rate,
    )


@dataclass(frozen=True)
class Estimate:
    items: int
    expected_requests: float
    transfer_bytes: float
    transfer_bytes_upper: float
    storage_bytes: float
    storage_bytes_upper: float
    download_seconds: float
    download_seconds_upper: float
    storage_cost_usd: float
    egress_cost_usd: float
    request_cost_usd: float
    total_cost_usd: float
    total_cost_usd_upper: float
    useful_items: float
    useful_items_per_gb: float | None
    cost_usd_per_useful_item: float | None


@dataclass(frozen=True)
class _Totals:
    """Somas parciais; permitem avaliar cada candidato em tempo constante."""

    items: int = 0
    requests: float = 0.0
    transfer: float = 0.0
    transfer_up: float = 0.0
    storage: float = 0.0
    storage_up: float = 0.0
    useful: float = 0.0
    seconds: float = 0.0
    seconds_up: float = 0.0
    rate_seconds: float = 0.0
    storage_usd: float = 0.0
    storage_usd_up: float = 0.0
    egress_usd: float = 0.0
    egress_usd_up: float = 0.0
    request_usd: float = 0.0

    def add(self, cost: ItemCost, a: Assumptions) -> "_Totals":
        bytes_per_s = a.bandwidth_mbps * 1_000_000 / 8
        waiting = cost.requests * a.latency_s / a.concurrency
        keep = a.storage_months * a.storage_usd_per_gb_month / GB
        read = a.egress_reads * a.egress_usd_per_gb / GB
        return _Totals(
            items=self.items + 1,
            requests=self.requests + cost.requests,
            transfer=self.transfer + cost.transfer_bytes,
            transfer_up=self.transfer_up + cost.transfer_bytes_upper,
            storage=self.storage + cost.storage_bytes,
            storage_up=self.storage_up + cost.storage_bytes_upper,
            useful=self.useful + cost.useful_items,
            seconds=self.seconds + cost.transfer_bytes / bytes_per_s + waiting,
            seconds_up=self.seconds_up + cost.transfer_bytes_upper / bytes_per_s + waiting,
            rate_seconds=self.rate_seconds + cost.requests / a.max_requests_per_s,
            storage_usd=self.storage_usd + cost.storage_bytes * keep,
            storage_usd_up=self.storage_usd_up + cost.storage_bytes_upper * keep,
            egress_usd=self.egress_usd + cost.storage_bytes * read,
            egress_usd_up=self.egress_usd_up + cost.storage_bytes_upper * read,
            request_usd=self.request_usd + cost.requests * a.usd_per_1000_requests / 1000,
        )

    def result(self) -> Estimate:
        total = self.storage_usd + self.egress_usd + self.request_usd
        return Estimate(
            items=self.items,
            expected_requests=self.requests,
            transfer_bytes=self.transfer,
            transfer_bytes_upper=self.transfer_up,
            storage_bytes=self.storage,
            storage_bytes_upper=self.storage_up,
            download_seconds=max(self.seconds, self.rate_seconds),
            download_seconds_upper=max(self.seconds_up, self.rate_seconds),
            storage_cost_usd=self.storage_usd,
            egress_cost_usd=self.egress_usd,
            request_cost_usd=self.request_usd,
            total_cost_usd=total,
            total_cost_usd_upper=self.storage_usd_up + self.egress_usd_up + self.request_usd,
            useful_items=self.useful,
            useful_items_per_gb=self.useful / (self.transfer / GB) if self.transfer else None,
            cost_usd_per_useful_item=total / self.useful if self.useful else None,
        )


def estimate(costs: list[tuple[ItemCost, Assumptions]]) -> Estimate:
    """Soma custos por item; cada item carrega as premissas da sua modalidade.

    Banda, latência, concorrência e limite de taxa são aplicados por item, de
    modo que o tempo total supõe execução sequencial entre modalidades.
    """
    totals = _Totals()
    for cost, assumptions in costs:
        totals = totals.add(cost, assumptions)
    return totals.result()


@dataclass(frozen=True)
class Limits:
    """Tetos de aprovação, comparados com os limites superiores. ``None`` = livre."""

    max_requests: float | None = None
    max_transfer_bytes: float | None = None
    max_storage_bytes: float | None = None
    max_seconds: float | None = None
    max_cost_usd: float | None = None

    def __post_init__(self) -> None:
        for name, value in asdict(self).items():
            if value is not None and not (math.isfinite(value) and value >= 0):
                raise ValueError(f"{name} deve ser um número finito não negativo")

    def violations(self, result: Estimate) -> list[str]:
        checks = (
            ("max_requests", self.max_requests, result.expected_requests),
            ("max_transfer_bytes", self.max_transfer_bytes, result.transfer_bytes_upper),
            ("max_storage_bytes", self.max_storage_bytes, result.storage_bytes_upper),
            ("max_seconds", self.max_seconds, result.download_seconds_upper),
            ("max_cost_usd", self.max_cost_usd, result.total_cost_usd_upper),
        )
        return [name for name, limit, value in checks if limit is not None and value > limit]


@dataclass(frozen=True)
class Selection:
    selected: list[int]
    rejected: dict[int, list[str]]
    estimate: Estimate
    target_useful_items: float | None
    target_met: bool | None
    # Subconjunto de ``selected`` aprovado pela cota de auditoria aleatória.
    audit: tuple[int, ...] = ()


def select_within_budget(
    ranked: list[tuple[ItemCost, Assumptions]],
    limits: Limits,
    target_useful_items: float | None = None,
    *,
    groups: list[str] | None = None,
    max_per_group: int | None = None,
    audit_order: list[int] | None = None,
    audit_fraction: float = 0.0,
) -> Selection:
    """Percorre candidatos já ordenados e aprova o mínimo necessário.

    Para ao atingir a meta de itens úteis. Um candidato que estouraria algum
    teto é recusado, mas os seguintes (menores) ainda são avaliados. É uma
    heurística gulosa, não um ótimo global.

    ``max_per_group`` limita os aprovados com o mesmo valor em ``groups``.

    Com ``audit_fraction > 0``, a seleção só por ordem (``n`` aprovados) é
    calculada primeiro. A cota de auditoria é ``round(fração * n)``, no mínimo
    1 e, se a fração for menor que 1, no máximo ``n - 1``. Os últimos aprovados
    cedem essas vagas a candidatos ordenados abaixo do último daqueles ``n``,
    tomados na sequência de ``audit_order``. Vagas que a auditoria não preencher voltam à ordem
    original. Tetos, limite por grupo e meta valem em todas as etapas; como
    itens auditados podem ser maiores, o total aprovado pode ser menor.
    """
    if not 0 <= audit_fraction <= 1:
        raise ValueError("audit_fraction deve estar entre 0 e 1")
    if max_per_group is not None and (groups is None or len(groups) != len(ranked)):
        raise ValueError("max_per_group exige um grupo por candidato")
    if audit_fraction > 0 and (audit_order is None or sorted(audit_order) != list(range(len(ranked)))):
        raise ValueError("audit_fraction exige audit_order com todos os candidatos")

    selected: list[int] = []
    rejected: dict[int, list[str]] = {}
    per_group: dict[str, int] = {}
    totals = _Totals()
    current = totals.result()

    def fill(order: list[int], quota: int | None = None) -> None:
        nonlocal totals, current
        added = 0
        for index in order:
            if quota is not None and added >= quota:
                return
            if target_useful_items is not None and current.useful_items >= target_useful_items:
                rejected[index] = ["meta_ja_atingida"]
                continue
            if max_per_group is not None and per_group.get(groups[index], 0) >= max_per_group:
                rejected[index] = ["limite_por_dominio"]
                continue
            trial_totals = totals.add(*ranked[index])
            trial = trial_totals.result()
            broken = limits.violations(trial)
            if broken:
                rejected[index] = [f"orcamento:{name}" for name in broken]
                continue
            totals = trial_totals
            current = trial
            selected.append(index)
            rejected.pop(index, None)
            added += 1
            if max_per_group is not None:
                per_group[groups[index]] = per_group.get(groups[index], 0) + 1

    everyone = list(range(len(ranked)))
    fill(everyone)
    audit: list[int] = []
    count = len(selected)
    quota = 0
    if audit_fraction > 0 and count:
        quota = max(1, math.floor(audit_fraction * count + 0.5))
        if audit_fraction < 1:
            quota = min(quota, count - 1)
    if quota:
        baseline = set(selected)
        top = selected[: count - quota]
        selected, per_group, totals = [], {}, _Totals()
        current, rejected = totals.result(), {}
        fill(top)
        before = len(selected)
        # Só quem está abaixo do último aprovado: recusas do topo não viram "auditoria".
        last = max(baseline)
        fill([index for index in audit_order if index > last], quota)
        audit = selected[before:]
        taken = set(selected)
        fill([index for index in everyone if index not in taken])
    met = None if target_useful_items is None else current.useful_items >= target_useful_items
    chosen = set(selected)
    return Selection(
        sorted(chosen),
        {index: rejected[index] for index in everyone if index not in chosen},
        current,
        target_useful_items,
        met,
        tuple(sorted(audit)),
    )


def candidates_needed(target_useful_items: float, assumptions: Assumptions) -> int | None:
    """Menor número de candidatos cujo valor esperado atinge a meta."""
    if not (math.isfinite(target_useful_items) and target_useful_items >= 0):
        raise ValueError("a meta deve ser um número finito não negativo")
    per_item = item_cost(0, assumptions).useful_items
    if per_item <= 0 or not math.isfinite(target_useful_items / per_item):
        return None
    return math.ceil(target_useful_items / per_item - 1e-9)
