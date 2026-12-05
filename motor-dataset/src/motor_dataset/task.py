"""Perfil de tarefa: arquivo YAML ou JSON que descreve uma pesquisa.

O arquivo é entrada não confiável: tem tamanho limitado, é lido com
``safe_load``, recusa chaves desconhecidas e não converte tipos. YAML exige o
extra opcional ``task``; JSON funciona só com a biblioteca padrão.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from pathlib import Path

from .calculator.budget import Assumptions, Limits
from .research.orchestrator import ResearchConfig

MAX_TASK_BYTES = 256_000
MAX_LIST_ITEMS = 1000
MAX_TEXT_CHARS = 2000


@dataclass(frozen=True)
class TaskProfile:
    """Valores validados; contém apenas o que o arquivo declarou."""

    data: dict


def _text(name: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_TEXT_CHARS:
        raise ValueError(f"{name} deve ser um texto não vazio de até {MAX_TEXT_CHARS} caracteres")
    return value


def _texts(name: str, value: object) -> tuple[str, ...]:
    if not isinstance(value, list) or len(value) > MAX_LIST_ITEMS:
        raise ValueError(f"{name} deve ser uma lista de até {MAX_LIST_ITEMS} textos")
    return tuple(_text(name, item) for item in value)


def _integer(name: str, value: object) -> int:
    # ``bool`` é subclasse de ``int`` e não é aceito.
    if type(value) is not int or abs(value) >= 2**63:
        raise ValueError(f"{name} deve ser um número inteiro")
    return value


def _number(name: str, value: object) -> float:
    if type(value) not in (int, float) or not -1e300 < value < 1e300:  # recusa NaN
        raise ValueError(f"{name} deve ser um número finito")
    return float(value)


def _positive(name: str, value: object) -> int:
    if _integer(name, value) < 1:
        raise ValueError(f"{name} deve ser positivo")
    return value


def _fraction(name: str, value: object) -> float:
    number = _number(name, value)
    if not 0 <= number <= 1:
        raise ValueError(f"{name} deve estar entre 0 e 1")
    return number


def _optional(check):
    return lambda name, value: None if value is None else check(name, value)


def _mapping(name: str, value: object, schema: dict) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{name} deve ser um mapeamento")
    unknown = sorted(str(key) for key in value if key not in schema)
    if unknown:
        raise ValueError(f"chaves desconhecidas em {name}: {', '.join(unknown)}")
    return {key: schema[key](f"{name}.{key}", item) for key, item in value.items()}


_LIMITS = {key: _optional(_number) for key in asdict(Limits())}
_ASSUMPTIONS = {
    key: _integer if type(default) is int else _number for key, default in asdict(Assumptions()).items()
}
_SCHEMA = {
    "queries": _texts,
    "modalities": _texts,
    "confusing_cases": _texts,
    "limit_per_query": _integer,
    "allowed_licenses": _optional(_texts),
    "min_score": _number,
    "min_width": _integer,
    "min_height": _integer,
    "max_duration_s": _optional(_number),
    "video_kbps": _optional(_number),
    "min_sample": _integer,
    "target_useful_items": _optional(_number),
    "max_per_domain": _optional(_positive),
    "random_audit_fraction": _fraction,
    "audit_seed": _text,
    "limits": lambda name, value: _mapping(name, value, _LIMITS),
    "assumptions": lambda name, value: _mapping(name, value, _ASSUMPTIONS),
}


def _unique_keys(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("chave repetida no JSON")
    return result


def _unique_loader(yaml):
    """``SafeLoader`` que recusa chaves repetidas em vez de manter a última."""

    class UniqueKeyLoader(yaml.SafeLoader):
        def construct_mapping(self, node, deep=False):
            keys = [self.construct_object(key, deep=True) for key, _ in node.value]
            if any(key in keys[:position] for position, key in enumerate(keys)):
                raise ValueError("chave repetida no YAML")
            return super().construct_mapping(node, deep)

    return UniqueKeyLoader


def _parse(path: Path, text: str) -> object:
    if path.suffix.lower() == ".json":
        return json.loads(text, object_pairs_hook=_unique_keys)
    try:
        import yaml
    except ImportError as error:
        raise ValueError("arquivos YAML exigem o extra: pip install 'motor-dataset[task]'") from error
    try:
        return yaml.load(text, Loader=_unique_loader(yaml))
    # Marcas explícitas inválidas (``!!bool x``) escapam como erros comuns.
    except (yaml.YAMLError, AttributeError, KeyError, TypeError) as error:
        raise ValueError(f"YAML inválido: {error}") from error


def load_task(path: str | Path) -> TaskProfile:
    """Lê e valida um perfil; ``.json`` é JSON, qualquer outra extensão é YAML."""
    path = Path(path)
    with path.open("rb") as stream:
        content = stream.read(MAX_TASK_BYTES + 1)
    if len(content) > MAX_TASK_BYTES:
        raise ValueError(f"perfil de tarefa maior que {MAX_TASK_BYTES} bytes")
    try:
        raw = _parse(path, content.decode("utf-8-sig"))
    except RecursionError as error:
        raise ValueError("perfil de tarefa aninhado demais") from error
    profile = TaskProfile(_mapping("tarefa", raw, _SCHEMA))
    if "queries" not in profile.data:
        raise ValueError("o perfil de tarefa precisa de queries")
    # As faixas válidas são as de ResearchConfig, Limits e Assumptions.
    ResearchConfig(**research_kwargs(profile))
    return profile


def research_kwargs(
    profile: TaskProfile,
    limits: dict | None = None,
    assumptions: dict | None = None,
    **overrides: object,
) -> dict:
    """Argumentos de ``ResearchConfig``; sobrescritas ``None`` mantêm o perfil.

    ``limits`` e ``assumptions`` são sobrescritos campo a campo.
    """
    kwargs = dict(profile.data)
    for name, cls, given in (("limits", Limits, limits), ("assumptions", Assumptions, assumptions)):
        merged = dict(kwargs.get(name, {}))
        merged.update({key: value for key, value in (given or {}).items() if value is not None})
        unknown = sorted(set(merged) - set(asdict(cls())))
        if unknown:
            raise ValueError(f"chaves desconhecidas em {name}: {', '.join(unknown)}")
        kwargs[name] = cls(**merged)
    unknown = sorted(set(overrides) - set(_SCHEMA))
    if unknown:
        raise ValueError(f"sobrescritas desconhecidas: {', '.join(unknown)}")
    for key, value in overrides.items():
        if value is not None:
            kwargs[key] = tuple(value) if isinstance(value, list) else value
    return kwargs


def task_fingerprint(profile: TaskProfile) -> str:
    """SHA-256 do perfil normalizado; independe de formatação e ordem das chaves."""
    payload = json.dumps(profile.data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8", "surrogatepass")).hexdigest()
