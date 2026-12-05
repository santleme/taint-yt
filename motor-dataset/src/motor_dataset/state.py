"""Estado retomável das verificações de conformidade, em SQLite.

Cada resultado verificado é gravado assim que sai, de modo que uma execução
interrompida pode ser retomada sem repetir requisições. Falhas passageiras não
são guardadas e resultados antigos são verificados de novo.
"""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from .research.compliance import ComplianceChecker, ComplianceResult
from .research.http import Response

DEFAULT_MAX_AGE = timedelta(hours=24)
TRANSIENT_REASONS = frozenset(
    {"host_limitado", "falha_de_rede", "robots_indisponivel", "tdmrep_indisponivel"}
)
_TRANSIENT_STATUS = re.compile(r"head_status_(429|5[0-9]{2})")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    settings TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS checks (
    run_id TEXT NOT NULL REFERENCES runs(run_id),
    url TEXT NOT NULL,
    modality TEXT NOT NULL,
    result TEXT NOT NULL,
    checked_at TEXT NOT NULL,
    PRIMARY KEY (run_id, url, modality)
);
"""


def is_transient(result: ComplianceResult) -> bool:
    """Indica um resultado que pode mudar numa nova tentativa."""
    return any(
        reason in TRANSIENT_REASONS or _TRANSIENT_STATUS.fullmatch(reason) for reason in result.reasons
    )


def _encode(result: ComplianceResult) -> str:
    head = result.head
    return json.dumps(
        {
            "robots_allowed": result.robots_allowed,
            "tdm_reserved": result.tdm_reserved,
            "reasons": result.reasons,
            "final_url": result.final_url,
            # Respostas a HEAD não têm corpo.
            "head": None
            if head is None
            else {"status": head.status, "headers": head.headers, "elapsed_s": head.elapsed_s},
        }
    )


def _decode(payload: str, checked_at: datetime) -> ComplianceResult:
    values = json.loads(payload)
    head = values.pop("head")
    return ComplianceResult(**values, head=None if head is None else Response(**head), checked_at=checked_at)


class RunStore:
    """Execuções e verificações, indexadas por ``run_id``."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    @contextmanager
    def _connect(self):
        """Uma transação por operação: confirmada na saída, fechada em seguida."""
        try:
            connection = sqlite3.connect(self.path)
            try:
                with connection:
                    yield connection
            finally:
                connection.close()
        except sqlite3.Error as error:
            raise ValueError(f"falha no estado {self.path}: {error}") from error

    def create_run(self, settings: dict) -> str:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        run_id = str(uuid.uuid4())
        with self._connect() as connection:
            connection.executescript(_SCHEMA)
            connection.execute(
                "INSERT INTO runs VALUES (?, ?, ?)",
                (run_id, json.dumps(settings, sort_keys=True), datetime.now(timezone.utc).isoformat()),
            )
        return run_id

    def settings(self, run_id: str) -> dict:
        """Configuração gravada na criação; ``ValueError`` se a execução não existe."""
        row = None
        if self.path.is_file():
            with self._connect() as connection:
                row = connection.execute("SELECT settings FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        if row is None:
            raise ValueError(f"execução desconhecida: {run_id}")
        return json.loads(row[0])

    def load(self, run_id: str, url: str, modality: str) -> ComplianceResult | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT result, checked_at FROM checks WHERE run_id = ? AND url = ? AND modality = ?",
                (run_id, url, modality),
            ).fetchone()
        return None if row is None else _decode(row[0], datetime.fromisoformat(row[1]))

    def save(self, run_id: str, url: str, modality: str, result: ComplianceResult, checked_at: datetime) -> None:
        with self._connect() as connection:
            connection.execute(
                "INSERT OR REPLACE INTO checks VALUES (?, ?, ?, ?, ?)",
                (run_id, url, modality, _encode(result), checked_at.isoformat()),
            )


class ResumableChecker:
    """``ComplianceChecker`` que grava e reaproveita verificações.

    Sem ``run_id`` cria uma execução; com ``run_id`` retoma uma existente, desde
    que a tarefa e as configurações de conformidade sejam as mesmas.
    """

    def __init__(
        self,
        checker: ComplianceChecker,
        path: str | Path,
        run_id: str | None = None,
        task_fingerprint: str | None = None,
        max_age: timedelta = DEFAULT_MAX_AGE,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ):
        self.checker = checker
        self.store = RunStore(path)
        self.max_age = max_age
        self._now = now
        settings = {
            "user_agent": checker.user_agent,
            "tdm_agents": sorted(checker.tdm_agents),
            "allow_private_network": bool(getattr(checker.fetcher, "allow_private", False)),
            "task_fingerprint": task_fingerprint,
        }
        if run_id is None:
            run_id = self.store.create_run(settings)
        else:
            saved = self.store.settings(run_id)
            changed = [name for name, value in settings.items() if saved.get(name) != value]
            if changed:
                raise ValueError(f"não é possível retomar {run_id}; mudou: {', '.join(changed)}")
        self.run_id = run_id

    @property
    def user_agent(self) -> str:
        return self.checker.user_agent

    @property
    def tdm_agents(self) -> tuple[str, ...]:
        return self.checker.tdm_agents

    def fetch_approved(self, url: str, modality: str, max_bytes: int):
        """Leitura verificada; o corpo nunca é persistido."""
        return self.checker.fetch_approved(url, modality, max_bytes)

    def check(self, url: str, modality: str) -> ComplianceResult:
        cached = self.store.load(self.run_id, url, modality)
        # Uma data no futuro (relógio alterado) também não é confiável.
        if cached is not None and timedelta(0) <= self._now() - cached.checked_at <= self.max_age:
            return cached
        result = self.checker.check(url, modality)
        if not is_transient(result):
            self.store.save(self.run_id, url, modality, result, self._now())
        return result
