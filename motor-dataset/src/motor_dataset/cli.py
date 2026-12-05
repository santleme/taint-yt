"""Linha de comando: ``calc``, ``budget``, ``research`` e ``inspect``."""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter
from dataclasses import asdict
from pathlib import Path

from .calculator.budget import GB, Assumptions, Limits, SizeSample, candidates_needed, estimate, item_cost
from .calculator.expression import CalculationError, calculate
from .manifest import read_manifest, write_manifest
from .models import MODALITIES
from .research.compliance import AI_AGENTS, ComplianceChecker
from .research.http import FetchError, UrllibFetcher
from .research.orchestrator import ResearchConfig, run_research
from .research.sources import JsonlProvider, SearxngProvider, SourceError
from .research.video import VideoMetadataProvider
from .state import ResumableChecker
from .task import TaskProfile, load_task, research_kwargs, task_fingerprint

MAX_BUDGET_ITEMS = 1_000_000


def _assumption_arguments(parser: argparse.ArgumentParser, keep_unset: bool = False) -> None:
    """Com ``keep_unset``, opções omitidas ficam ``None`` e não sobrepõem o perfil."""
    group = parser.add_argument_group("premissas")
    for name, default in asdict(Assumptions()).items():
        group.add_argument(f"--{name.replace('_', '-')}", type=type(default),
                           default=None if keep_unset else default, help=f"padrão: {default}")


def _assumptions(args: argparse.Namespace) -> Assumptions:
    return Assumptions(**{name: getattr(args, name) for name in asdict(Assumptions())})


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="motor-dataset", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    calc = commands.add_parser("calc", help="expressão com unidades")
    calc.add_argument("expression")
    calc.add_argument("--to", help="unidade de destino")

    budget = commands.add_parser("budget", help="estimativa a partir de uma amostra de tamanhos")
    budget.add_argument("--items", type=int, help="número de candidatos")
    budget.add_argument("--target-useful-items", type=float, help="calcula o mínimo de candidatos")
    budget.add_argument("--sample-bytes", type=int, nargs="+", required=True)
    _assumption_arguments(budget)

    research = commands.add_parser("research", help="gera um manifesto Parquet")
    research.add_argument("--task", help="perfil declarativo (YAML ou JSON); opções da CLI prevalecem")
    research.add_argument("--resume", metavar="RUN_ID", help="reaproveita verificações já feitas")
    research.add_argument("--state-db", help="padrão: .motor-estado.sqlite ao lado de --out")
    research.add_argument("--query", action="append")
    research.add_argument("--modality", action="append", choices=MODALITIES)
    research.add_argument("--searxng", help="URL base de uma instância SearXNG")
    research.add_argument("--candidates", action="append", default=[], help="índice JSONL")
    research.add_argument("--video-url", action="append", default=[], help="página de vídeo (extra video)")
    research.add_argument("--video-search", help="prefixo de busca do yt-dlp, ex.: ytsearch")
    research.add_argument("--allow-unchecked-video-search", action="store_true",
                          help="aceita que a busca do yt-dlp não passa por robots/TDM nem controle de ritmo")
    research.add_argument("--video-language", action="append", help="idioma de legenda; padrão: pt, en")
    research.add_argument("--out", required=True)
    research.add_argument("--limit-per-query", type=int)
    research.add_argument("--allow-license", action="append", help="restringe às licenças dadas")
    research.add_argument("--min-score", type=float)
    research.add_argument("--min-width", type=int)
    research.add_argument("--min-height", type=int)
    research.add_argument("--max-duration-s", type=float)
    research.add_argument("--video-kbps", type=float, help="bitrate suposto para vídeos sem tamanho")
    research.add_argument("--min-sample", type=int)
    research.add_argument("--min-delay-s", type=float, default=0.5,
                          help="intervalo mínimo real entre requisições ao mesmo host")
    research.add_argument("--target-useful-items", type=float)
    research.add_argument("--max-per-domain", type=int, help="por host; subdomínios contam separadamente")
    research.add_argument("--random-audit-fraction", type=float)
    research.add_argument("--audit-seed")
    research.add_argument("--confusing-case", action="append", help="termo parecido que não serve")
    research.add_argument("--max-requests", type=float)
    research.add_argument("--max-transfer-gb", type=float)
    research.add_argument("--max-storage-gb", type=float)
    research.add_argument("--max-hours", type=float)
    research.add_argument("--max-cost-usd", type=float)
    research.add_argument("--ignore-ai-agent-rules", action="store_true",
                          help=f"não trata bloqueios a {', '.join(AI_AGENTS)} como reserva de TDM")
    research.add_argument("--allow-private-network", action="store_true",
                          help="permite candidatos em endereços internos")
    _assumption_arguments(research, keep_unset=True)

    inspect = commands.add_parser("inspect", help="resume um manifesto")
    inspect.add_argument("manifest")
    return parser


def _scaled(value: float | None, factor: float) -> float | None:
    return None if value is None else value * factor


def _budget(args: argparse.Namespace) -> dict:
    assumptions, sample = _assumptions(args), SizeSample.from_sizes(args.sample_bytes)
    items = args.items
    if items is None:
        if args.target_useful_items is None:
            raise ValueError("informe --items ou --target-useful-items")
        items = candidates_needed(args.target_useful_items, assumptions)
        if items is None:
            raise ValueError("com estas premissas nenhum item seria útil")
    if not 0 <= items <= MAX_BUDGET_ITEMS:
        raise ValueError(f"número de itens deve estar entre 0 e {MAX_BUDGET_ITEMS}")
    cost = item_cost(sample.mean_bytes, assumptions, sample.upper_bytes)
    return {"sample": asdict(sample), "budget": asdict(estimate([(cost, assumptions)] * items))}


def _config(args: argparse.Namespace, profile: TaskProfile) -> ResearchConfig:
    """Une o perfil (se houver) com as opções informadas na linha de comando."""
    kwargs = research_kwargs(
        profile,
        limits={
            "max_requests": args.max_requests,
            "max_transfer_bytes": _scaled(args.max_transfer_gb, GB),
            "max_storage_bytes": _scaled(args.max_storage_gb, GB),
            "max_seconds": _scaled(args.max_hours, 3600),
            "max_cost_usd": args.max_cost_usd,
        },
        assumptions={name: getattr(args, name) for name in asdict(Assumptions())},
        queries=args.query,
        modalities=args.modality,
        confusing_cases=args.confusing_case,
        allowed_licenses=args.allow_license,
        **{name: getattr(args, name) for name in (
            "limit_per_query", "min_score", "min_width", "min_height", "max_duration_s", "video_kbps",
            "min_sample", "target_useful_items", "max_per_domain", "random_audit_fraction", "audit_seed",
        )},
    )
    if not kwargs.get("queries"):
        raise ValueError("informe --query ou um --task com queries")
    return ResearchConfig(**kwargs)


def _research(args: argparse.Namespace) -> dict:
    profile = load_task(args.task) if args.task else TaskProfile({})
    config = _config(args, profile)
    if not (args.candidates or args.searxng or args.video_url or args.video_search):
        raise ValueError("informe --searxng, --candidates, --video-url ou --video-search")
    if not (math.isfinite(args.min_delay_s) and args.min_delay_s >= 0):
        raise ValueError("--min-delay-s deve ser um número finito não negativo")
    if args.video_search and not args.allow_unchecked_video_search:
        raise ValueError("--video-search exige --allow-unchecked-video-search: "
                         "as requisições de busca do yt-dlp não são verificadas")
    if (args.video_url or args.video_search) and "video" not in config.modalities:
        raise ValueError("fontes de vídeo exigem a modalidade video")
    state = Path(args.state_db) if args.state_db else Path(args.out).parent / ".motor-estado.sqlite"
    state.parent.mkdir(parents=True, exist_ok=True)
    checker = ResumableChecker(
        ComplianceChecker(
            UrllibFetcher(allow_private=args.allow_private_network),
            tdm_agents=() if args.ignore_ai_agent_rules else AI_AGENTS,
            min_delay_s=args.min_delay_s,
            # O limite de taxa é global e vale também para o próprio Estágio 1.
            global_delay_s=1 / config.assumptions.max_requests_per_s,
        ),
        state,
        run_id=args.resume,
        task_fingerprint=task_fingerprint(profile) if args.task else None,
    )
    print(f"run_id: {checker.run_id} (retome com --resume {checker.run_id} --state-db {state})",
          file=sys.stderr)
    providers = [JsonlProvider(path) for path in args.candidates]
    if args.searxng:
        # O endpoint de busca é escolhido pelo operador e pode ser local.
        providers.append(SearxngProvider(args.searxng, UrllibFetcher(allow_private=True)))
    video = None
    if args.video_url or args.video_search:
        video = VideoMetadataProvider(
            checker, urls=args.video_url, search_prefix=args.video_search,
            **({"languages": args.video_language} if args.video_language else {}),
        )
        providers.append(video)
    rows, run = run_research(config, providers, checker, run_id=checker.run_id)
    run["tdm_agents"] = list(checker.tdm_agents)
    run["resumed"] = bool(args.resume)
    if video is not None:
        run["video_skipped"] = [list(item) for item in video.skipped]
        run["unchecked_video_search"] = bool(args.video_search)
    write_manifest(args.out, rows, run)
    return {"manifest": args.out, "run_id": checker.run_id, **_summary(rows, run)}


def _summary(rows: list[dict], run: dict) -> dict:
    reasons = Counter(reason for row in rows for reason in row["rejection_reasons"])
    return {
        "counts": run["counts"],
        "rejection_reasons": dict(reasons.most_common()),
        "target_met": run["target_met"],
        "selection_strata": run.get("selection_strata"),
        "video_skipped": run.get("video_skipped", []),
        "budget": run["budget"],
    }


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "calc":
            value, unit = calculate(args.expression, args.to)
            output = {"value": value, "unit": unit}
        elif args.command == "budget":
            output = _budget(args)
        elif args.command == "research":
            output = _research(args)
        else:
            output = _summary(*read_manifest(args.manifest))
    except KeyboardInterrupt:
        print("interrompido; use o run_id acima com --resume", file=sys.stderr)
        return 130
    except (CalculationError, SourceError, FetchError, ValueError, OSError) as error:
        print(f"erro: {error}", file=sys.stderr)
        return 1
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
