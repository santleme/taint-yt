"""Contrato do Manifesto Parquet: a única interface entre os estágios.

Uma linha por candidato avaliado (aprovado ou recusado, para auditoria). O
orçamento agregado e as premissas ficam nos metadados do arquivo.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from .models import MODALITIES

SCHEMA_VERSION = "1.1"
METADATA_KEY = b"motor_dataset"
STATUSES = ("approved", "rejected")
RUN_KEYS = ("schema_version", "counts", "target_met", "budget")
ADDED_COLUMNS = ("segments", "caption_languages", "confusing_matches", "selection_stratum")
SIZE_SOURCES = ("declared", "head", "bitrate", "imputed", "unknown")

_timestamp = pa.timestamp("us", tz="UTC")


def _required(name: str, kind: pa.DataType) -> pa.Field:
    return pa.field(name, kind, nullable=False)


SCHEMA = pa.schema(
    [
        _required("record_id", pa.string()),
        _required("url", pa.string()),
        pa.field("final_url", pa.string()),
        _required("modality", pa.string()),
        _required("status", pa.string()),
        _required("rejection_reasons", pa.list_(pa.string())),
        pa.field("title", pa.string()),
        _required("source_provider", pa.string()),
        pa.field("query", pa.string()),
        pa.field("mime_type", pa.string()),
        pa.field("size_bytes", pa.int64()),
        _required("size_source", pa.string()),
        pa.field("width", pa.int64()),
        pa.field("height", pa.int64()),
        pa.field("duration_s", pa.float64()),
        pa.field("license", pa.string()),
        pa.field("robots_allowed", pa.bool_()),
        pa.field("tdm_reserved", pa.bool_()),
        pa.field("compliance_checked_at", _timestamp),
        _required("score_relevance", pa.float64()),
        _required("score_license", pa.float64()),
        _required("score_metadata", pa.float64()),
        _required("score_preliminary", pa.float64()),
        pa.field("expected_requests", pa.float64()),
        pa.field("expected_transfer_bytes", pa.float64()),
        pa.field("expected_storage_bytes", pa.float64()),
        _required("discovered_at", _timestamp),
        # Colunas da versão 1.1; ausentes em manifestos 1.0.
        pa.field("segments", pa.list_(pa.struct([("start_s", pa.float64()), ("end_s", pa.float64()), ("source", pa.string())]))),
        pa.field("caption_languages", pa.list_(pa.string())),
        pa.field("confusing_matches", pa.list_(pa.string())),
        pa.field("selection_stratum", pa.string()),
    ]
)


class ManifestError(ValueError):
    """Manifesto fora do contrato."""


def validate_rows(rows: list[dict]) -> None:
    seen: set[str] = set()
    for number, row in enumerate(rows):
        def fail(message: str) -> None:
            raise ManifestError(f"linha {number}: {message}")

        unknown = set(row) - set(SCHEMA.names)
        if unknown:
            fail(f"colunas desconhecidas: {sorted(unknown)}")
        for field in SCHEMA:
            if not field.nullable and row.get(field.name) is None:
                fail(f"campo obrigatório ausente: {field.name}")
        if row["record_id"] in seen:
            fail("record_id duplicado")
        seen.add(row["record_id"])
        if row["modality"] not in MODALITIES:
            fail("modalidade inválida")
        if row["status"] not in STATUSES:
            fail("status inválido")
        if row["size_source"] not in SIZE_SOURCES:
            fail("size_source inválido")
        for segment in row.get("segments") or []:
            start, end = (segment or {}).get("start_s"), (segment or {}).get("end_s")
            if start is None or end is None or not 0 <= start < end < float("inf"):
                fail("segmento inválido")
        stratum = row.get("selection_stratum")
        if stratum not in (None, "top", "audit") or (stratum and row["status"] != "approved"):
            fail("selection_stratum inválido")
        if row["status"] == "approved":
            if row["rejection_reasons"]:
                fail("aprovado não pode ter motivos de recusa")
            if row.get("robots_allowed") is not True or row.get("tdm_reserved") is not False:
                fail("aprovado exige robots permitido e ausência de reserva TDM verificada")
            for name in ("final_url", "size_bytes", "compliance_checked_at",
                         "expected_requests", "expected_transfer_bytes", "expected_storage_bytes"):
                if row.get(name) is None:
                    fail(f"aprovado exige {name}")
            if not row["final_url"].lower().startswith(("http://", "https://")):
                fail("aprovado exige final_url http(s)")
        elif not row["rejection_reasons"]:
            fail("recusado exige ao menos um motivo")


def write_manifest(path: str | Path, rows: list[dict], run: dict) -> None:
    """Valida e grava de forma atômica."""
    validate_rows(rows)
    payload = json.dumps({"schema_version": SCHEMA_VERSION, **run}, ensure_ascii=False, allow_nan=False)
    try:
        table = pa.Table.from_pylist(rows, schema=SCHEMA.with_metadata({METADATA_KEY: payload.encode()}))
    except (pa.ArrowException, TypeError, OverflowError) as error:
        raise ManifestError(f"valor incompatível com o schema: {error}") from error
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=target.parent, suffix=".tmp")
    os.close(handle)
    try:
        pq.write_table(table, temporary, compression="zstd")
        os.replace(temporary, target)
    finally:
        Path(temporary).unlink(missing_ok=True)


def read_manifest(path: str | Path) -> tuple[list[dict], dict]:
    """Retorna ``(linhas, metadados da execução)`` após validar o contrato."""
    try:
        table = pq.read_table(path)
    except pa.ArrowException as error:
        raise ManifestError(f"arquivo Parquet inválido: {error}") from error
    raw = (table.schema.metadata or {}).get(METADATA_KEY)
    if raw is None:
        raise ManifestError("arquivo sem metadados do motor_dataset")
    try:
        run = json.loads(raw)
    except (ValueError, RecursionError) as error:
        raise ManifestError("metadados da execução ilegíveis") from error
    if not isinstance(run, dict) or not set(RUN_KEYS) <= set(run):
        raise ManifestError("metadados da execução incompletos")
    if str(run.get("schema_version", "")).split(".")[0] != SCHEMA_VERSION.split(".")[0]:
        raise ManifestError(f"versão de schema incompatível: {run.get('schema_version')}")
    if run["schema_version"] == "1.0":
        for name in ADDED_COLUMNS:
            if name not in table.column_names:
                field = SCHEMA.field(name)
                table = table.append_column(field, pa.nulls(table.num_rows, field.type))
    missing = set(SCHEMA.names) - set(table.column_names)
    if missing:
        raise ManifestError(f"colunas ausentes: {sorted(missing)}")
    for field in SCHEMA:
        if table.schema.field(field.name).type != field.type:
            raise ManifestError(f"tipo incorreto na coluna {field.name}")
    rows = table.select(SCHEMA.names).to_pylist()
    validate_rows(rows)
    return rows, run


def approved_rows(path: str | Path) -> list[dict]:
    """Entrada do Estágio 2: somente o que foi aprovado."""
    rows, _ = read_manifest(path)
    return [row for row in rows if row["status"] == "approved"]
